"""CityPulse tool Lambda.

One Lambda serves all five tools that the AgentCore Gateway exposes to the
agent. The Gateway puts the tool name in the Lambda client context as
``<target>___<tool>`` and passes the tool arguments as the event.
"""

import logging
import math
import os
import re
import uuid
from datetime import date, timedelta
from decimal import Decimal
from functools import lru_cache

import boto3
from boto3.dynamodb.conditions import Attr
from botocore.exceptions import ClientError

logger = logging.getLogger()
logger.setLevel(logging.INFO)

REGION = os.environ.get("AWS_REGION", "us-west-2")
DEFAULT_SLA_DAYS = 7
DEFAULT_KB_MODEL = "us.anthropic.claude-sonnet-4-6"
VULNERABLE_ZONES = ("school", "hospital", "clinic", "mosque")
SEVERITIES = ("low", "medium", "high")
# One status field ("status") is used everywhere. These values count as still open.
OPEN_STATUSES = ["NEW", "ESCALATED"]

ddb = boto3.resource("dynamodb", region_name=REGION)
ssm = boto3.client("ssm", region_name=REGION)
kb = boto3.client("bedrock-agent-runtime", region_name=REGION)
sns = boto3.client("sns", region_name=REGION)
geo_places = boto3.client("geo-places", region_name=REGION)
sts = boto3.client("sts", region_name=REGION)


# ---------------------------------------------------------------------------
# Configuration (read once per container, env vars win over SSM)
# ---------------------------------------------------------------------------

@lru_cache(maxsize=None)
def _setting(env_name, ssm_name):
    value = os.environ.get(env_name)
    if value:
        return value
    return ssm.get_parameter(Name=ssm_name)["Parameter"]["Value"]


def _reports_table():
    return ddb.Table(_setting("REPORTS_TABLE", "/app/workshop/citypulse/reports-table"))


def _kb_id():
    return _setting("KNOWLEDGE_BASE_ID", "/app/workshop/citypulse/knowledge-base-id")


def _alerts_topic():
    return _setting("ALERTS_TOPIC_ARN", "/app/workshop/citypulse/alerts-topic-arn")


@lru_cache(maxsize=None)
def _kb_model_arn():
    """retrieve_and_generate needs a full ARN. Accept an ARN, or turn a model or
    inference profile id into one."""
    model = os.environ.get("BEDROCK_MODEL_ID", DEFAULT_KB_MODEL)
    if model.startswith("arn:"):
        return model
    if model.split(".")[0] in ("us", "eu", "apac", "global"):
        account = sts.get_caller_identity()["Account"]
        return f"arn:aws:bedrock:{REGION}:{account}:inference-profile/{model}"
    return f"arn:aws:bedrock:{REGION}::foundation-model/{model}"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _parse_days(text):
    """First whole number in the Knowledge Base answer, or the default SLA."""
    match = re.search(r"\d+", text or "")
    days = int(match.group()) if match else DEFAULT_SLA_DAYS
    return days if days > 0 else DEFAULT_SLA_DAYS


def _haversine_km(lat1, lon1, lat2, lon2):
    r = 6371.0
    lat1, lon1, lat2, lon2 = map(math.radians, [lat1, lon1, lat2, lon2])
    a = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2)
    return r * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def _geocode(location):
    """Geocode free text inside the UAE with Amazon Location (geo-places).
    Returns (lat, lon, label), or None if nothing matched."""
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


def _sla_days(category):
    try:
        answer = kb.retrieve_and_generate(
            input={"text": f"Resolution time in days for a {category} issue?"},
            retrieveAndGenerateConfiguration={
                "type": "KNOWLEDGE_BASE",
                "knowledgeBaseConfiguration": {
                    "knowledgeBaseId": _kb_id(),
                    "modelArn": _kb_model_arn(),
                },
            },
        )
        return _parse_days(answer["output"]["text"])
    except Exception:
        logger.exception("Knowledge Base lookup failed, using %s days", DEFAULT_SLA_DAYS)
        return DEFAULT_SLA_DAYS


def _no_photo(photo_key):
    return not photo_key or str(photo_key).strip().lower() in ("none", "null", "")


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------

def submit_report(category, description, severity, location, resident_id, photo_key=None):
    category = category.strip().lower()
    severity = severity.strip().lower()
    if severity not in SEVERITIES:
        severity = "medium"

    sla_days = _sla_days(category)

    # Vulnerability-based prioritisation: halve the SLA near schools, hospitals, etc.
    vulnerable = any(zone in location.lower() for zone in VULNERABLE_ZONES)
    if vulnerable:
        severity = "high"
        description = f"{description} [VULNERABLE ZONE ESCALATION]"
        sla_days = max(1, sla_days // 2)

    today = date.today()
    # Date for readability plus a random suffix so reports never overwrite each other.
    report_id = f"R-{today:%y%m%d}-{uuid.uuid4().hex[:8].upper()}"
    due = today + timedelta(days=sla_days)

    item = {
        "report_id": report_id,
        "category": category,
        "description": description,
        "severity": severity,
        "status": "NEW",
        "location": location,
        "resident_id": resident_id,
        "reported_date": today.isoformat(),
        "due_date": due.isoformat(),
        "sla_days": sla_days,
    }
    if not _no_photo(photo_key):
        item["photo_key"] = photo_key

    # Save coordinates so nearby search can find this report. A failed lookup still files it.
    try:
        geo = _geocode(location)
    except Exception:
        logger.exception("Geocoding failed for %r", location)
        geo = None
    if geo:
        lat, lon, label = geo
        item["latitude"] = Decimal(str(lat))  # DynamoDB needs Decimal, not float
        item["longitude"] = Decimal(str(lon))
        item["location_label"] = label

    _reports_table().put_item(
        Item=item,
        ConditionExpression="attribute_not_exists(report_id)",
    )
    return {
        "report_id": report_id,
        "severity": severity,
        "expected_resolution": due.isoformat(),
        "vulnerability_override": vulnerable,
        "geocoded": bool(geo),
    }


def find_nearby_reports(location, category, radius_km=1):
    geo = _geocode(location)
    if not geo:
        return {"error": "Could not find that location in the UAE."}
    lat1, lon1, _ = geo
    radius_km = float(radius_km)

    # Scan (all pages) for open reports of this category, then filter by distance.
    table = _reports_table()
    scan_kwargs = {
        "FilterExpression": Attr("category").eq(category.strip().lower())
        & Attr("status").is_in(OPEN_STATUSES),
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
        if dist <= radius_km:
            clusters.append({
                "report_id": item["report_id"],
                "location": item.get("location", ""),
                "status": item["status"],
                "distance_km": round(dist, 2),
            })
    clusters.sort(key=lambda c: c["distance_km"])
    return {"nearby_reports_found": len(clusters), "clusters": clusters}


def check_report_status(report_id):
    item = _reports_table().get_item(Key={"report_id": report_id}).get("Item")
    if not item:
        return {"error": f"Report {report_id} not found"}

    reported = date.fromisoformat(item["reported_date"])
    sla_days = int(item["sla_days"])
    due = date.fromisoformat(item["due_date"]) if "due_date" in item else reported + timedelta(days=sla_days)
    return {
        "report_id": report_id,
        "status": item["status"],
        "days_open": (date.today() - reported).days,
        "sla_days": sla_days,
        "due_date": due.isoformat(),
        "overdue": item["status"] in OPEN_STATUSES and date.today() > due,
    }


def escalate_report(report_id):
    try:
        _reports_table().update_item(
            Key={"report_id": report_id},
            UpdateExpression="SET #s = :s",
            ConditionExpression="attribute_exists(report_id)",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":s": "ESCALATED"},
        )
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return {"error": f"Report {report_id} not found"}
        raise
    return {"escalated": True, "report_id": report_id}


def send_community_alert(location, message, radius_km=1):
    resp = sns.publish(
        TopicArn=_alerts_topic(),
        Subject="CityPulse hazard alert",
        Message=f"CityPulse Hazard Alert for {location} ({radius_km} km radius):\n\n{message}",
    )
    return {"sent": True, "broadcast_location": location, "message_id": resp.get("MessageId")}


TOOLS = {
    "submit_report": submit_report,
    "find_nearby_reports": find_nearby_reports,
    "check_report_status": check_report_status,
    "escalate_report": escalate_report,
    "send_community_alert": send_community_alert,
}


def _tool_name(context):
    custom = getattr(getattr(context, "client_context", None), "custom", None) or {}
    raw = custom.get("bedrockAgentCoreToolName", "")
    return raw.split("___")[-1]


def handler(event, context):
    tool = _tool_name(context)
    fn = TOOLS.get(tool)
    if fn is None:
        return {"error": f"Unknown tool '{tool}'"}
    try:
        return fn(**(event or {}))
    except TypeError as e:
        # Missing or unexpected arguments from the model
        return {"error": f"Bad arguments for {tool}: {e}"}
    except Exception as e:
        logger.exception("Tool %s failed", tool)
        return {"error": f"{tool} failed: {e}"}
