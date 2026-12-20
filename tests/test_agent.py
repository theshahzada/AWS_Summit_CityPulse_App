"""Agent-side tests. The model is not called; Strands' direct tool calls run
the real tool functions (through the same schemas as the Gateway) against moto."""
import importlib
import json
import socket
import threading
import time
from types import SimpleNamespace

import boto3
import pytest
import requests

from conftest import FakeGeo, FakeKB


@pytest.fixture
def main(aws, monkeypatch):
    monkeypatch.setenv("CITYPULSE_LOCAL_TOOLS", "1")
    monkeypatch.setenv("PHOTOS_BUCKET", "citypulse-photos")
    boto3.client("s3", region_name="us-west-2").create_bucket(
        Bucket="citypulse-photos", CreateBucketConfiguration={"LocationConstraint": "us-west-2"})
    import local_tools
    importlib.reload(local_tools)
    monkeypatch.setattr(local_tools.citypulse_lambda, "geo_places", FakeGeo())
    monkeypatch.setattr(local_tools.citypulse_lambda, "kb", FakeKB())
    import main as m
    importlib.reload(m)
    return m


def test_local_tools_match_gateway_schema(main):
    import local_tools
    names = sorted(t.tool_name for t in local_tools.TOOLS)
    assert names == sorted(local_tools.citypulse_lambda.TOOLS)


def test_agent_runs_full_flow_with_direct_tool_calls(main):
    from strands import Agent
    import local_tools
    agent = Agent(tools=local_tools.TOOLS, callback_handler=None, model=main.BedrockModel(model_id="x"))

    def res(r):
        return json.loads(r["content"][0]["text"]) if "text" in r["content"][0] else r["content"][0]["json"]

    filed = res(agent.tool.submit_report(category="pothole", description="Big hole", severity="high",
                                         location="Safa Park", resident_id="r1", record_direct_tool_call=False))
    assert filed["report_id"].startswith("R-")
    near = res(agent.tool.find_nearby_reports(location="Al Safa School", radius_km=2, category="pothole",
                                              record_direct_tool_call=False))
    assert near["nearby_reports_found"] == 1
    st = res(agent.tool.check_report_status(report_id=filed["report_id"], record_direct_tool_call=False))
    assert st["status"] == "NEW"
    assert res(agent.tool.escalate_report(report_id=filed["report_id"], record_direct_tool_call=False))["escalated"]
    assert res(agent.tool.send_community_alert(location="Safa Park", radius_km=1, message="Hazard / خطر",
                                               record_direct_tool_call=False))["sent"]


class FakeAgent:
    seen = {}

    def __init__(self, **kwargs):
        FakeAgent.seen = kwargs

    def __call__(self, content):
        FakeAgent.seen["content"] = content
        return "Report filed."


def test_entrypoint_builds_content_with_png_photo(main, monkeypatch):
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 20
    boto3.client("s3", region_name="us-west-2").put_object(Bucket="citypulse-photos", Key="p/1.png", Body=png)
    monkeypatch.setattr(main, "Agent", FakeAgent)
    out = main.handler({"prompt": "Pothole here", "photo_key": "p/1.png", "actor_id": "r9"},
                       SimpleNamespace(session_id="s1"))
    assert out == {"result": "Report filed.", "photo_key": "p/1.png"}
    c = FakeAgent.seen["content"]
    assert c[0]["text"] == "[resident_id: r9, photo_key: p/1.png]"
    assert c[2]["image"]["format"] == "png" and c[2]["image"]["source"]["bytes"] == png
    assert len(FakeAgent.seen["tools"]) == 5 and FakeAgent.seen["session_manager"] is None


def test_entrypoint_missing_photo_and_empty_prompt(main, monkeypatch):
    monkeypatch.setattr(main, "Agent", FakeAgent)
    main.handler({"prompt": "hi", "photo_key": "missing.jpg"}, None)
    assert "could not be loaded" in FakeAgent.seen["content"][2]["text"]
    assert "error" in main.handler({"prompt": "  "}, None)


def test_uploaded_photo_is_sent_to_model_and_saved(main, monkeypatch):
    import base64
    png = b"\x89PNG\r\n\x1a\n" + b"1" * 50
    monkeypatch.setattr(main, "Agent", FakeAgent)
    out = main.handler({"prompt": "", "photo_base64": "data:image/png;base64," + base64.b64encode(png).decode(),
                        "actor_id": "r2", "language": "ar"}, None)
    key = out["photo_key"]
    assert key.startswith("uploads/") and key.endswith(".png")
    stored = boto3.client("s3", region_name="us-west-2").get_object(Bucket="citypulse-photos", Key=key)["Body"].read()
    assert stored == png
    c = FakeAgent.seen["content"]
    assert c[0]["text"] == f"[resident_id: r2, photo_key: {key}, preferred_language: Arabic]"
    assert c[1]["image"]["format"] == "png" and c[1]["image"]["source"]["bytes"] == png
    assert "photo" in c[2]["text"]


def test_uploaded_photo_without_bucket(main, monkeypatch):
    import base64
    monkeypatch.setattr(main, "Agent", FakeAgent)
    monkeypatch.setattr(main, "PHOTOS_BUCKET", None)
    jpg = b"\xff\xd8\xff\xe0" + b"2" * 20
    out = main.handler({"prompt": "Pothole", "photo_base64": base64.b64encode(jpg).decode()}, None)
    assert out["photo_key"] is None
    assert FakeAgent.seen["content"][2]["image"]["format"] == "jpeg"


def test_bad_or_huge_photo_rejected(main):
    import base64
    assert "could not be read" in main.handler({"photo_base64": "not base64!!"}, None)["error"]
    big = base64.b64encode(b"\xff\xd8" + b"0" * 4_000_000).decode()
    assert "too large" in main.handler({"photo_base64": big}, None)["error"]


def test_missing_aws_credentials_gives_clear_error(main, monkeypatch):
    from botocore.exceptions import NoCredentialsError

    class NoCredsAgent(FakeAgent):
        def __call__(self, content):
            raise NoCredentialsError()
    monkeypatch.setattr(main, "Agent", NoCredsAgent)
    out = main.handler({"prompt": "hi"}, None)
    assert out["code"] == "no_credentials" and "aws configure" in out["error"]


def test_image_format_sniffing(main):
    assert main._image_format(b"\xff\xd8\xff\xe0") == "jpeg"
    assert main._image_format(b"GIF89a....") == "gif"
    assert main._image_format(b"RIFF\x00\x00\x00\x00WEBPVP8") == "webp"


def test_gateway_token_is_cached(main, monkeypatch):
    for k, v in {"GATEWAY_TOKEN_URL": "https://auth.example/oauth2/token", "GATEWAY_CLIENT_ID": "cid",
                 "GATEWAY_CLIENT_SECRET": "sec", "GATEWAY_SCOPE": "citypulse/invoke"}.items():
        monkeypatch.setenv(k, v)
    calls = []

    def fake_post(url, data, auth, headers, timeout):
        calls.append((url, data, auth))
        return SimpleNamespace(raise_for_status=lambda: None,
                               json=lambda: {"access_token": "tok", "expires_in": 3600})
    monkeypatch.setattr(main.requests, "post", fake_post)
    main._token.update(value=None, expires_at=0)
    assert main._access_token() == "tok" and main._access_token() == "tok"
    assert calls == [("https://auth.example/oauth2/token",
                      {"grant_type": "client_credentials", "scope": "citypulse/invoke"}, ("cid", "sec"))]


def test_agentcore_server_runs_locally(main, monkeypatch):
    """Start the real AgentCore HTTP server and call /ping and /invocations."""
    monkeypatch.setattr(main, "Agent", FakeAgent)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    threading.Thread(target=main.app.run, kwargs={"port": port, "host": "127.0.0.1"}, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(50):
        try:
            if requests.get(f"{base}/ping", timeout=1).ok:
                break
        except requests.ConnectionError:
            time.sleep(0.1)
    assert requests.get(f"{base}/ping").json()["status"].lower().startswith("healthy")
    r = requests.post(f"{base}/invocations", json={"prompt": "Broken streetlight on Al Wasl Road", "actor_id": "r1"},
                      headers={"X-Amzn-Bedrock-AgentCore-Runtime-Session-Id": "local-session-0000000000000000001"})
    assert r.status_code == 200 and r.json()["result"] == "Report filed."
    page = requests.get(f"{base}/")
    assert page.ok and "CityPulse" in page.text and "/invocations" in page.text and "العربية" in page.text


@pytest.mark.parametrize("prompt,photo,lang,expect", [
    ("Big pothole outside Al Safa School", False, "en", ["Report filed", "Al Safa School", "High"]),
    ("", True, "en", ["I looked at your photo", "pothole"]),
    ("A streetlight is not working at Kite Beach", False, "en", ["streetlight", "Kite Beach"]),
    ("The waste bins are overflowing at Al Barsha", False, "en", ["waste", "Al Barsha"]),
    ("There is a water leak at ", False, "en", ["urgent", "Al Karama"]),
    ("What is the status of my report R-261201-ABCD1234", False, "en", ["R-261201-ABCD1234", "ESCALATED"]),
    ("hello", False, "en", ["I'm CityPulse"]),
    ("توجد حفرة في الطريق عند مدرسة الصفا", False, "ar", ["تم تسجيل البلاغ", "عالية"]),
    ("يوجد تسرب مياه عند ", True, "ar", ["اطّلعت على الصورة", "تسرب"]),
    ("مرحبا", False, "ar", ["سيتي بالس"]),
])
def test_demo_mode_replies(main, monkeypatch, prompt, photo, lang, expect):
    import base64
    monkeypatch.setattr(main, "DEMO_MODE", True)
    monkeypatch.setattr(main, "DEMO_DELAY_SECONDS", 0)
    monkeypatch.setattr(main, "Agent", None)  # the model must not be used in demo mode
    event = {"prompt": prompt, "language": lang}
    if photo:
        event["photo_base64"] = base64.b64encode(b"\xff\xd8\xff\xe0" + b"0" * 10).decode()
    out = main.handler(event, None)
    assert out["demo"] is True
    for text in expect:
        assert text in out["result"], (text, out["result"])


def test_demo_photo_is_served(main):
    from starlette.testclient import TestClient
    r = TestClient(main.app).get("/demo-photo.jpg")
    assert r.status_code == 200 and r.content[:2] == b"\xff\xd8"
