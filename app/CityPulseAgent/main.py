import os
import time

import boto3
import requests
from bedrock_agentcore.runtime import BedrockAgentCoreApp
from mcp.client.streamable_http import streamablehttp_client
from strands import Agent
from strands.tools.mcp import MCPClient
from bedrock_agentcore.memory.integrations.strands.config import AgentCoreMemoryConfig
from bedrock_agentcore.memory.integrations.strands.session_manager import AgentCoreMemorySessionManager

REGION = "us-west-2"
app = BedrockAgentCoreApp()
s3 = boto3.client("s3", region_name=REGION)
ssm = boto3.client("ssm", region_name=REGION)
secrets = boto3.client("secretsmanager", region_name=REGION)

# ARNs and IDs loaded dynamically from environment variables
PHOTOS_BUCKET = os.environ.get("PHOTOS_BUCKET")
MEMORY_ID = os.environ.get("MEMORY_ID")


def _config(env_name, ssm_name, required=True):
    """Read a setting from the environment, falling back to SSM Parameter Store."""
    value = os.environ.get(env_name)
    if value:
        return value
    try:
        return ssm.get_parameter(Name=ssm_name, WithDecryption=True)["Parameter"]["Value"]
    except ssm.exceptions.ParameterNotFound:
        if required:
            raise RuntimeError(f"Set {env_name} or the SSM parameter {ssm_name}")
        return None


# AgentCore Gateway (MCP endpoint in front of the citypulse Lambda) and its
# Cognito inbound auth. Env vars win; otherwise the SSM parameters are used.
GATEWAY_URL = _config("GATEWAY_URL", "/app/workshop/citypulse/gateway-url")
TOKEN_URL = _config("GATEWAY_TOKEN_URL", "/app/workshop/citypulse/cognito-token-url")
CLIENT_ID = _config("GATEWAY_CLIENT_ID", "/app/workshop/citypulse/cognito-client-id")
CLIENT_SECRET_ARN = os.environ.get("GATEWAY_CLIENT_SECRET_ARN")
SCOPE = _config("GATEWAY_SCOPE", "/app/workshop/citypulse/cognito-scope", required=False)

_token = {"value": None, "expires_at": 0.0}


def _client_secret():
    if CLIENT_SECRET_ARN:
        return secrets.get_secret_value(SecretId=CLIENT_SECRET_ARN)["SecretString"]
    return _config("GATEWAY_CLIENT_SECRET", "/app/workshop/citypulse/cognito-client-secret")


def _access_token():
    """Cognito client-credentials token for the Gateway, cached until shortly before expiry."""
    if _token["value"] and time.time() < _token["expires_at"] - 60:
        return _token["value"]
    data = {"grant_type": "client_credentials"}
    if SCOPE:
        data["scope"] = SCOPE
    resp = requests.post(
        TOKEN_URL,
        data=data,
        auth=(CLIENT_ID, _client_secret()),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=10,
    )
    resp.raise_for_status()
    body = resp.json()
    _token["value"] = body["access_token"]
    _token["expires_at"] = time.time() + int(body.get("expires_in", 3600))
    return _token["value"]


def _gateway_client():
    return MCPClient(
        lambda: streamablehttp_client(
            GATEWAY_URL, headers={"Authorization": f"Bearer {_access_token()}"}
        )
    )


def _list_all_tools(client):
    """Gateway pages tools/list results, so follow the pagination token."""
    tools, token = [], None
    while True:
        page = client.list_tools_sync(pagination_token=token)
        tools.extend(page)
        token = page.pagination_token
        if not token:
            return tools


SYSTEM_PROMPT = """You are CityPulse, a municipal issue assistant for Dubai Municipality.
Your tool names may carry a target prefix such as "citypulse___"; submit_report means the tool whose name ends in submit_report, and so on.
Workflow, in order:
1. If the resident sends a photo, analyze it for the issue category and a severity of low, medium, or high. If the photo contains MULTIPLE distinct hazards (e.g., a pothole AND a broken streetlight), you must call submit_report separately for each hazard.
2. Confirm the location with the resident before filing.
3. File the report with submit_report, passing the resident_id and photo_key given in the request header, then call find_nearby_reports for the same category.
4. Use check_report_status, and call escalate_report for any report that is past its resolution deadline.
5. Call send_community_alert only when there is a safety hazard. Format the message argument to include both an English warning and an Arabic translation of that exact warning.
Always reply to the resident in the language they used. Be concise. Confirm details before taking an action."""


@app.entrypoint
def handler(event, context):
    prompt = event.get("prompt", "")
    photo_key = event.get("photo_key")
    resident_id = event.get("actor_id", "default_resident")

    # Initialize Memory
    memory_config = AgentCoreMemoryConfig(
        memory_id=MEMORY_ID,
        session_id=context.session_id,
        actor_id=resident_id,
    )
    session = AgentCoreMemorySessionManager(agentcore_memory_config=memory_config)

    # Process Multimodal Payload. The header line gives the model the IDs that
    # submit_report needs, since it cannot see the event itself.
    header = f"[resident_id: {resident_id}, photo_key: {photo_key or 'none'}]"
    content = [{"text": header}, {"text": prompt}]
    if photo_key:
        try:
            image_obj = s3.get_object(Bucket=PHOTOS_BUCKET, Key=photo_key)
            image_bytes = image_obj["Body"].read()
            content.append({"image": {"format": "jpeg", "source": {"bytes": image_bytes}}})
        except Exception:
            content.append({"text": f"[System Error: Could not load image {photo_key}]"})

    # The MCP session must stay open while the agent runs, because each tool
    # call goes back through the Gateway to the citypulse Lambda.
    gateway = _gateway_client()
    with gateway:
        agent = Agent(
            system_prompt=SYSTEM_PROMPT,
            tools=_list_all_tools(gateway),
            session_manager=session,
        )
        result = agent(content)
    return {"result": str(result)}


if __name__ == "__main__":
    app.run()
