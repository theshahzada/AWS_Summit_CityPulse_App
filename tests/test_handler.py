from datetime import date, timedelta
from types import SimpleNamespace



def ctx(tool):
    return SimpleNamespace(client_context=SimpleNamespace(custom={"bedrockAgentCoreToolName": f"citypulse___{tool}"}))


def call(lam, tool, **args):
    return lam.handler(args, ctx(tool))


def test_submit_report_stores_report(lam):
    out = call(lam, "submit_report", category="Pothole", description="Deep hole", severity="Medium",
               location="Safa Park entrance", photo_key="none", resident_id="r1")
    assert out["report_id"].startswith(f"R-{date.today():%y%m%d}-")
    assert out["geocoded"] and not out["vulnerability_override"]
    assert out["expected_resolution"] == (date.today() + timedelta(days=10)).isoformat()

    item = lam._reports_table().get_item(Key={"report_id": out["report_id"]})["Item"]
    assert item["status"] == "NEW" and item["category"] == "pothole" and item["severity"] == "medium"
    assert "photo_key" not in item and float(item["latitude"]) == 25.187


def test_kb_gets_model_arn(lam):
    call(lam, "submit_report", category="pothole", description="x", severity="low",
         location="Safa Park", resident_id="r1")
    from conftest import FakeKB
    arn = FakeKB.calls[-1]["retrieveAndGenerateConfiguration"]["knowledgeBaseConfiguration"]["modelArn"]
    assert arn.startswith("arn:aws:bedrock:us-west-2:") and arn.endswith("inference-profile/us.anthropic.claude-sonnet-4-6")


def test_vulnerable_zone_halves_sla_and_raises_severity(lam):
    out = call(lam, "submit_report", category="pothole", description="Hole", severity="low",
               location="Outside Al Safa School", photo_key="photos/a.jpg", resident_id="r1")
    assert out["vulnerability_override"] and out["severity"] == "high"
    assert out["expected_resolution"] == (date.today() + timedelta(days=5)).isoformat()


def test_report_ids_are_unique(lam):
    ids = {call(lam, "submit_report", category="garbage", description="x", severity="low",
                location="Dubai Mall", resident_id="r1")["report_id"] for _ in range(20)}
    assert len(ids) == 20


def test_kb_failure_falls_back_to_default_sla(lam, monkeypatch):
    def boom(**_):
        raise RuntimeError("KB down")
    monkeypatch.setattr(lam.kb, "retrieve_and_generate", boom)
    out = call(lam, "submit_report", category="pothole", description="x", severity="low",
               location="Dubai Mall", resident_id="r1")
    assert out["expected_resolution"] == (date.today() + timedelta(days=7)).isoformat()


def test_unknown_location_still_files_report(lam):
    out = call(lam, "submit_report", category="pothole", description="x", severity="low",
               location="Somewhere unknown", resident_id="r1")
    assert out["report_id"] and out["geocoded"] is False


def test_find_nearby_reports(lam):
    near = call(lam, "submit_report", category="pothole", description="x", severity="low",
                location="Safa Park", resident_id="r1")["report_id"]
    call(lam, "submit_report", category="pothole", description="x", severity="low",
         location="Dubai Mall", resident_id="r2")
    call(lam, "submit_report", category="streetlight", description="x", severity="low",
         location="Safa Park", resident_id="r3")
    out = call(lam, "find_nearby_reports", location="Al Safa School", radius_km=2, category="Pothole")
    assert out["nearby_reports_found"] == 1
    assert out["clusters"][0]["report_id"] == near and 0.5 < out["clusters"][0]["distance_km"] < 2

    out = call(lam, "find_nearby_reports", location="Al Safa School", radius_km=10, category="pothole")
    assert out["nearby_reports_found"] == 2
    assert [c["distance_km"] for c in out["clusters"]] == sorted(c["distance_km"] for c in out["clusters"])


def test_find_nearby_unknown_location(lam):
    assert "error" in call(lam, "find_nearby_reports", location="Atlantis", radius_km=1, category="pothole")


def test_status_and_escalation(lam):
    rid = call(lam, "submit_report", category="pothole", description="x", severity="low",
               location="Dubai Mall", resident_id="r1")["report_id"]
    st = call(lam, "check_report_status", report_id=rid)
    assert st["status"] == "NEW" and st["days_open"] == 0 and st["sla_days"] == 10 and st["overdue"] is False

    # Backdate it past its due date
    lam._reports_table().update_item(
        Key={"report_id": rid}, UpdateExpression="SET reported_date = :r, due_date = :d",
        ExpressionAttributeValues={":r": (date.today() - timedelta(days=12)).isoformat(),
                                   ":d": (date.today() - timedelta(days=2)).isoformat()})
    st = call(lam, "check_report_status", report_id=rid)
    assert st["overdue"] is True and st["days_open"] == 12

    assert call(lam, "escalate_report", report_id=rid) == {"escalated": True, "report_id": rid}
    assert call(lam, "check_report_status", report_id=rid)["status"] == "ESCALATED"
    # Escalated reports still count as open for nearby search
    assert call(lam, "find_nearby_reports", location="Dubai Mall", radius_km=1, category="pothole")["nearby_reports_found"] == 1


def test_missing_report(lam):
    assert "error" in call(lam, "check_report_status", report_id="R-NOPE")
    assert "error" in call(lam, "escalate_report", report_id="R-NOPE")
    # escalate must not create a phantom item
    assert "Item" not in lam._reports_table().get_item(Key={"report_id": "R-NOPE"})


def test_send_community_alert(lam, aws):
    out = call(lam, "send_community_alert", location="Al Wasl Road", radius_km=2,
               message="Open manhole, keep away. فتحة صرف مفتوحة، ابتعدوا.")
    assert out["sent"] and out["message_id"]


def test_bad_tool_and_bad_args(lam):
    assert "Unknown tool" in call(lam, "delete_everything")["error"]
    assert "Bad arguments" in call(lam, "check_report_status")["error"]
    assert "Unknown tool" in lam.handler({}, SimpleNamespace(client_context=None))["error"]
