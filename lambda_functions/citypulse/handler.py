import json
import os
import boto3
import math
import re
import uuid
from datetime import date, timedelta
from decimal import Decimal
from boto3.dynamodb.conditions import Attr

REGION = "us-west-2"
ddb = boto3.resource("dynamodb", region_name=REGION)
ssm = boto3.client("ssm", region_name=REGION)
kb = boto3.client("bedrock-agent-runtime", region_name=REGION)
sns = boto3.client("sns", region_name=REGION)
geo_places = boto3.client("geo-places", region_name=REGION)

def _param(name):
    return ssm.get_parameter(Name=name)["Parameter"]["Value"]

REPORTS_TABLE = _param("/app/workshop/citypulse/reports-table")
KB_ID = _param("/app/workshop/citypulse/knowledge-base-id")
ALERTS_TOPIC = _param("/app/workshop/citypulse/alerts-topic-arn")

# One status field ("status") is used everywhere. These values count as still open.
OPEN_STATUSES = ["NEW", "ESCALATED"]

def _parse_days(text):
    # Extracts the first integer found in the Knowledge Base response
    match = re.search(r'\d+', text)
    return int(match.group()) if match else 7

def _haversine_km(lat1, lon1, lat2, lon2):
    R = 6371.0
    lat1, lon1, lat2, lon2 = map(math.radians, [lat1, lon1, lat2, lon2])
    a = math.sin((lat2 - lat1)/2)**2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1)/2)**2
    return R * (2 * math.atan2(math.sqrt(a), math.sqrt(1 - a)))

def _geocode(location):
    """Geocode free text inside the UAE with Amazon Location (geo-places).
    Returns (lat, lon, label) or None if nothing matched."""
    resp = geo_places.geocode(
        QueryText=location,
        Filter={"IncludeCountries": ["ARE"]},
        MaxResults=1,
    )
    items = resp.get("ResultItems", [])
    if not items or "Position" not in items[0]:
        return None
    lon, lat = items[0]["Position"]  # Position is [longitude, latitude]
    return lat, lon, items[0].get("Title", location)

def submit_report(category, description, severity, location, photo_key, resident_id):
    # Query Knowledge Base for standard municipal SLA
    answer = kb.retrieve_and_generate(
        input={"text": f"Resolution time in days for a {category} issue?"},
        retrieveAndGenerateConfiguration={
            "type": "KNOWLEDGE_BASE",
            "knowledgeBaseConfiguration": {
                "knowledgeBaseId": KB_ID,
                "modelArn": os.environ.get("BEDROCK_MODEL_ID", "us.anthropic.claude-sonnet-4-6"),
            },
        },
    )
    sla_days = _parse_days(answer["output"]["text"])
    
    # Vulnerability-Based Prioritization
    vulnerable_zones = ["school", "hospital", "clinic", "mosque"]
    vulnerable = any(zone in location.lower() for zone in vulnerable_zones)
    if vulnerable:
        severity = "high"
        description += " [VULNERABLE ZONE ESCALATION]"
        sla_days = max(1, sla_days // 2)

    # Unique ID: date for readability + random suffix so reports never overwrite each other
    report_id = f"R-{date.today().strftime('%y%m%d')}-{uuid.uuid4().hex[:8].upper()}"
    due = (date.today() + timedelta(days=sla_days)).isoformat()

    item = {
        "report_id": report_id,
        "category": category,
        "description": description,
        "severity": severity,
        "status": "NEW",
        "location": location,
        "resident_id": resident_id,
        "reported_date": date.today().isoformat(),
        "sla_days": str(sla_days),
    }
    if photo_key:
        item["photo_key"] = photo_key

    # Save coordinates so nearby search can find this report. A failed lookup still files the report.
    try:
        geo = _geocode(location)
    except Exception:
        geo = None
    if geo:
        lat, lon, label = geo
        item["latitude"] = Decimal(str(lat))  # DynamoDB needs Decimal, not float
        item["longitude"] = Decimal(str(lon))
        item["location_label"] = label

    # Guard against the (very unlikely) ID collision instead of silently overwriting
    ddb.Table(REPORTS_TABLE).put_item(
        Item=item,
        ConditionExpression="attribute_not_exists(report_id)",
    )
    return {
        "report_id": report_id,
        "expected_resolution": due,
        "vulnerability_override": vulnerable,
        "geocoded": bool(geo),
    }

def find_nearby_reports(location, radius_km, category):
    try:
        # Geocode strictly bounded to the UAE
        geo = _geocode(location)
        if not geo:
            return {"error": "Could not map location within the UAE."}
        lat1, lon1, _ = geo

        # Scan (all pages) for open reports of this category, then filter by distance
        table = ddb.Table(REPORTS_TABLE)
        scan_kwargs = {
            "FilterExpression": Attr("category").eq(category) & Attr("status").is_in(OPEN_STATUSES),
        }
        items = []
        while True:
            response = table.scan(**scan_kwargs)
            items.extend(response.get("Items", []))
            if "LastEvaluatedKey" not in response:
                break
            scan_kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]

        clusters = []
        for item in items:
            if "latitude" not in item or "longitude" not in item:
                continue  # never geocoded; don't treat as (0, 0)
            dist = _haversine_km(lat1, lon1, float(item["latitude"]), float(item["longitude"]))
            if dist <= float(radius_km):
                clusters.append({
                    "report_id": item["report_id"],
                    "location": item.get("location", ""),
                    "status": item["status"],
                    "distance_km": round(dist, 2),
                })
        clusters.sort(key=lambda c: c["distance_km"])

        return {"nearby_reports_found": len(clusters), "clusters": clusters}
    except Exception as e:
        return {"error": str(e)}

def check_report_status(report_id):
    resp = ddb.Table(REPORTS_TABLE).get_item(Key={"report_id": report_id})
    if 'Item' not in resp:
        return {"error": "Report not found"}
    
    item = resp['Item']
    reported = date.fromisoformat(item['reported_date'])
    days_open = (date.today() - reported).days
    return {"status": item['status'], "days_open": days_open, "sla_days": int(item['sla_days'])}

def escalate_report(report_id):
    ddb.Table(REPORTS_TABLE).update_item(
        Key={"report_id": report_id},
        UpdateExpression="SET #s = :s",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={":s": "ESCALATED"}
    )
    return {"escalated": True, "report_id": report_id}

def send_community_alert(location, radius_km, message):
    sns.publish(
        TopicArn=ALERTS_TOPIC,
        Message=f"CityPulse Hazard Alert for {location} ({radius_km}km radius):\n\n{message}"
    )
    return {"sent": True, "broadcast_location": location}

def handler(event, context):
    raw = context.client_context.custom.get("bedrockAgentCoreToolName", "")
    tool = raw.split("___")[-1] if "___" in raw else raw.split("__")[-1]
    
    if tool == "submit_report": return submit_report(**event)
    if tool == "check_report_status": return check_report_status(**event)
    if tool == "find_nearby_reports": return find_nearby_reports(**event)
    if tool == "escalate_report": return escalate_report(**event)
    if tool == "send_community_alert": return send_community_alert(**event)
    
    return {"error": f"unknown tool {tool}"}
