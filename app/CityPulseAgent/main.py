"""CityPulse agent: AgentCore Runtime entrypoint.

A Strands agent that helps Dubai residents report city issues. Its tools are
served by the citypulse Lambda behind an AgentCore Gateway (MCP), reached with
a Cognito client-credentials token. For local runs without a Gateway, set
CITYPULSE_LOCAL_TOOLS=1 and the same tool functions are called in-process.
"""

import base64
import binascii
import contextlib
import logging
import os
import time
import uuid
from datetime import date
from pathlib import Path

import boto3
import requests
from botocore.exceptions import NoCredentialsError
from bedrock_agentcore.runtime import BedrockAgentCoreApp
from starlette.responses import FileResponse, HTMLResponse
from strands import Agent
from strands.models import BedrockModel
from strands.tools.mcp import MCPClient

logger = logging.getLogger("citypulse")
logging.basicConfig(level=logging.INFO)

REGION = os.environ.get("AWS_REGION", "us-west-2")
PHOTOS_BUCKET = os.environ.get("PHOTOS_BUCKET")
MEMORY_ID = os.environ.get("MEMORY_ID")
MODEL_ID = os.environ.get("AGENT_MODEL_ID", "us.anthropic.claude-sonnet-4-6")
LOCAL_TOOLS = os.environ.get("CITYPULSE_LOCAL_TOOLS") == "1"
DEMO_MODE = os.environ.get("CITYPULSE_DEMO") == "1"  # scripted replies, no AWS needed
DEMO_DELAY_SECONDS = float(os.environ.get("CITYPULSE_DEMO_DELAY", "1.2"))
STATIC_DIR = Path(__file__).with_name("static")
MAX_PHOTO_BYTES = 3_750_000  # Bedrock's limit for one image
LANGUAGES = {"en": "English", "ar": "Arabic"}

app = BedrockAgentCoreApp()
s3 = boto3.client("s3", region_name=REGION)
ssm = boto3.client("ssm", region_name=REGION)
secrets = boto3.client("secretsmanager", region_name=REGION)

SYSTEM_PROMPT = """You are CityPulse, a municipal issue assistant for Dubai Municipality.
Your tool names may carry a target prefix such as "citypulse___"; submit_report means the tool whose name ends in submit_report, and so on.
Workflow, in order:
1. If the resident sends a photo, analyze it for the issue category and a severity of low, medium, or high. If the photo contains MULTIPLE distinct hazards (e.g., a pothole AND a broken streetlight), you must call submit_report separately for each hazard.
2. Confirm the location with the resident before filing.
3. File the report with submit_report, passing the resident_id and photo_key given in the request header, then call find_nearby_reports for the same category.
4. Use check_report_status, and call escalate_report for any report whose status says it is overdue.
5. Call send_community_alert only when there is a safety hazard. Format the message argument to include both an English warning and an Arabic translation of that exact warning.
Always reply to the resident in the language they used; if the request header gives a preferred_language, use that language. Be concise. Confirm details before taking an action."""


# ---------------------------------------------------------------------------
# Configuration: env vars win, SSM Parameter Store is the fallback
# ---------------------------------------------------------------------------

def _config(env_name, ssm_name, required=True):
    value = os.environ.get(env_name)
    if value:
        return value
    try:
        return ssm.get_parameter(Name=ssm_name, WithDecryption=True)["Parameter"]["Value"]
    except ssm.exceptions.ParameterNotFound:
        if required:
            raise RuntimeError(f"Set {env_name} or the SSM parameter {ssm_name}")
        return None


# ---------------------------------------------------------------------------
# Gateway access (Cognito client-credentials token, cached until near expiry)
# ---------------------------------------------------------------------------

_token = {"value": None, "expires_at": 0.0}


def _client_secret():
    secret_arn = os.environ.get("GATEWAY_CLIENT_SECRET_ARN")
    if secret_arn:
        return secrets.get_secret_value(SecretId=secret_arn)["SecretString"]
    return _config("GATEWAY_CLIENT_SECRET", "/app/workshop/citypulse/cognito-client-secret")


def _access_token():
    if _token["value"] and time.time() < _token["expires_at"] - 60:
        return _token["value"]
    data = {"grant_type": "client_credentials"}
    scope = _config("GATEWAY_SCOPE", "/app/workshop/citypulse/cognito-scope", required=False)
    if scope:
        data["scope"] = scope
    resp = requests.post(
        _config("GATEWAY_TOKEN_URL", "/app/workshop/citypulse/cognito-token-url"),
        data=data,
        auth=(_config("GATEWAY_CLIENT_ID", "/app/workshop/citypulse/cognito-client-id"), _client_secret()),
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
        url=_config("GATEWAY_URL", "/app/workshop/citypulse/gateway-url"),
        headers={"Authorization": f"Bearer {_access_token()}"},
    )


def _list_all_tools(client):
    """The Gateway pages tools/list results, so follow the pagination token."""
    tools, token = [], None
    while True:
        page = client.list_tools_sync(pagination_token=token)
        tools.extend(page)
        token = page.pagination_token
        if not token:
            return tools


@contextlib.contextmanager
def _tools():
    """Yield the agent's tools. The MCP session must stay open while the agent
    runs, because each tool call goes back through the Gateway."""
    if LOCAL_TOOLS:
        from local_tools import TOOLS  # noqa: PLC0415  (local runs only)
        yield TOOLS
        return
    gateway = _gateway_client()
    with gateway:
        yield _list_all_tools(gateway)


# ---------------------------------------------------------------------------
# Request handling
# ---------------------------------------------------------------------------

def _image_format(data):
    """Bedrock wants the real image format, so sniff it from the bytes."""
    if data.startswith(b"\x89PNG"):
        return "png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return "jpeg"


def _save_upload(image_bytes, fmt):
    """Store an uploaded photo in the photos bucket so the report can point at it.
    Returns the S3 key, or None when no bucket is configured or the upload fails."""
    if not PHOTOS_BUCKET:
        return None
    key = f"uploads/{date.today():%Y/%m/%d}/{uuid.uuid4().hex}.{'jpg' if fmt == 'jpeg' else fmt}"
    try:
        s3.put_object(Bucket=PHOTOS_BUCKET, Key=key, Body=image_bytes, ContentType=f"image/{fmt}")
        return key
    except Exception:
        logger.exception("Could not save the uploaded photo to S3")
        return None


def _decode_photo(photo_base64):
    """Accepts plain base64 or a data URL. Returns bytes, or raises ValueError."""
    if "," in photo_base64[:100] and photo_base64.startswith("data:"):
        photo_base64 = photo_base64.split(",", 1)[1]
    try:
        data = base64.b64decode(photo_base64, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("The photo could not be read.")
    if len(data) > MAX_PHOTO_BYTES:
        raise ValueError("The photo is too large (max 3.75 MB).")
    return data


def _build_content(prompt, resident_id, photo_key, photo_bytes=None, language=None):
    """The header line gives the model the IDs submit_report needs, since it
    cannot see the request itself."""
    image_bytes = photo_bytes
    if image_bytes is None and photo_key:
        try:
            image_bytes = s3.get_object(Bucket=PHOTOS_BUCKET, Key=photo_key)["Body"].read()
        except Exception:
            logger.exception("Could not load photo %s", photo_key)

    header = f"[resident_id: {resident_id}, photo_key: {photo_key or 'none'}"
    if language in LANGUAGES:
        header += f", preferred_language: {LANGUAGES[language]}"
    header += "]"
    content = [{"text": header}]
    if prompt:
        content.append({"text": prompt})
    if image_bytes is not None:
        content.append({"image": {"format": _image_format(image_bytes), "source": {"bytes": image_bytes}}})
        if not prompt:
            content.append({"text": "The resident sent this photo of a city problem."})
    elif photo_key:
        content.append({"text": f"[System note: the photo {photo_key} could not be loaded]"})
    return content


def _session_manager(session_id, resident_id):
    if not MEMORY_ID:
        return None  # no AgentCore Memory configured (e.g. a local run)
    from bedrock_agentcore.memory.integrations.strands.config import AgentCoreMemoryConfig
    from bedrock_agentcore.memory.integrations.strands.session_manager import AgentCoreMemorySessionManager

    config = AgentCoreMemoryConfig(memory_id=MEMORY_ID, session_id=session_id, actor_id=resident_id)
    return AgentCoreMemorySessionManager(agentcore_memory_config=config, region_name=REGION)


@app.entrypoint
def handler(event, context=None):
    prompt = (event.get("prompt") or "").strip()
    photo_key = event.get("photo_key")
    photo_base64 = event.get("photo_base64")
    if not prompt and not photo_key and not photo_base64:
        return {"error": "Send a 'prompt' and/or a photo."}
    resident_id = event.get("actor_id") or "default_resident"
    language = event.get("language")
    session_id = getattr(context, "session_id", None) or event.get("session_id") or str(uuid.uuid4())

    photo_bytes = None
    if photo_base64:
        try:
            photo_bytes = _decode_photo(photo_base64)
        except ValueError as e:
            return {"error": str(e)}

    if DEMO_MODE:
        import demo  # noqa: PLC0415
        time.sleep(DEMO_DELAY_SECONDS)  # feel like a real agent turn
        return {"result": demo.reply(prompt, bool(photo_bytes or photo_key), language), "demo": True}

    if photo_bytes is not None:
        photo_key = _save_upload(photo_bytes, _image_format(photo_bytes)) or photo_key

    content = _build_content(prompt, resident_id, photo_key, photo_bytes, language)
    with _tools() as tools:
        agent = Agent(
            model=BedrockModel(model_id=MODEL_ID, region_name=REGION),
            system_prompt=SYSTEM_PROMPT,
            tools=tools,
            session_manager=_session_manager(session_id, resident_id),
            callback_handler=None,
        )
        try:
            result = agent(content)
        except Exception as e:  # strands may wrap the botocore error
            if not isinstance(e, NoCredentialsError) and "Unable to locate credentials" not in str(e):
                raise
            return {"error": "AWS credentials are not set up on this computer. Run 'aws configure', or start the server with CITYPULSE_DEMO=1 for demo mode.",
                    "code": "no_credentials"}
    return {"result": str(result).strip(), "photo_key": photo_key}


def _chat_page(request):
    """The CityPulse chat page (open http://localhost:8080/)."""
    return HTMLResponse((Path(__file__).with_name("chat.html")).read_text(encoding="utf-8"))


def _demo_photo(request):
    """Sample city-problem photo for demos."""
    return FileResponse(STATIC_DIR / "demo-pothole.jpg", media_type="image/jpeg")


app.add_route("/", _chat_page, methods=["GET"])
app.add_route("/demo-photo.jpg", _demo_photo, methods=["GET"])


if __name__ == "__main__":
    app.run()
