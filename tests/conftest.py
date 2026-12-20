import importlib.util
import os
import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app" / "CityPulseAgent"))

os.environ.update({
    "AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing",
    "AWS_SESSION_TOKEN": "testing", "AWS_DEFAULT_REGION": "us-west-2", "AWS_REGION": "us-west-2",
})

# Places used in tests: (lon, lat) as Amazon Location returns them
PLACES = {
    "al safa school": [55.2300, 25.1850],
    "safa park": [55.2400, 25.1870],        # ~1 km from the school
    "dubai mall": [55.2796, 25.1972],       # ~5 km away
}


class FakeGeo:
    def geocode(self, QueryText, Filter, MaxResults):
        assert Filter == {"IncludeCountries": ["ARE"]}
        for name, pos in PLACES.items():
            if name in QueryText.lower():
                return {"ResultItems": [{"Title": name.title(), "Position": pos}]}
        return {"ResultItems": []}


class FakeKB:
    answer = "Potholes are fixed within 10 days."
    calls = []

    def retrieve_and_generate(self, **kwargs):
        self.calls.append(kwargs)
        return {"output": {"text": self.answer}}


@pytest.fixture
def aws():
    with mock_aws():
        ddb = boto3.client("dynamodb", region_name="us-west-2")
        ddb.create_table(
            TableName="citypulse-reports",
            KeySchema=[{"AttributeName": "report_id", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "report_id", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        topic = boto3.client("sns", region_name="us-west-2").create_topic(Name="citypulse-alerts")["TopicArn"]
        ssm = boto3.client("ssm", region_name="us-west-2")
        ssm.put_parameter(Name="/app/workshop/citypulse/reports-table", Value="citypulse-reports", Type="String")
        ssm.put_parameter(Name="/app/workshop/citypulse/knowledge-base-id", Value="KB123", Type="String")
        ssm.put_parameter(Name="/app/workshop/citypulse/alerts-topic-arn", Value=topic, Type="String")
        yield {"topic": topic}


@pytest.fixture
def lam(aws, monkeypatch):
    """The Lambda handler module, loaded fresh inside the moto mock."""
    spec = importlib.util.spec_from_file_location(
        "citypulse_handler", ROOT / "lambda_functions" / "citypulse" / "handler.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    FakeKB.calls = []
    monkeypatch.setattr(mod, "geo_places", FakeGeo())
    monkeypatch.setattr(mod, "kb", FakeKB())
    return mod
