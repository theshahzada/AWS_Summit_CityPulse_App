# CityPulse

Built by Team 6 at the AWS Summit Dubai hackathon.

CityPulse is a municipal issue reporting assistant for Dubai Municipality. A resident sends a message, and optionally a photo, about a problem in the city (a pothole, a broken streetlight, overflowing waste). An agent running on Amazon Bedrock AgentCore works out the issue category and severity, confirms the location, files a report, looks for nearby reports of the same kind, escalates overdue reports, and sends a bilingual (English and Arabic) community alert when there is a safety hazard.

## How it fits together

```
Resident (text + optional photo in S3)
        │
        ▼
AgentCore Runtime ── app/CityPulseAgent/main.py (Strands agent + AgentCore Memory)
        │
        ▼  MCP tool calls, Cognito JWT
AgentCore Gateway
        │
        ▼
Lambda ── lambda_functions/citypulse/handler.py
        ├── DynamoDB          reports table
        ├── Bedrock KB        resolution times (SLA) per category
        ├── Amazon Location   geocoding (geo-places), limited to the UAE
        └── Amazon SNS        community alerts
```

All resources are in `us-west-2`.

## Repository layout

| Path | What it is |
| --- | --- |
| `app/CityPulseAgent/main.py` | AgentCore Runtime entrypoint. Builds a Strands `Agent` with the CityPulse system prompt, AgentCore Memory and the Gateway tools (through an MCP client), loads the resident's photo from S3 and passes it to the model. |
| `app/CityPulseAgent/local_tools.py` | Runs the Lambda's tools in-process, for trying the agent locally without a Gateway. |
| `app/CityPulseAgent/requirements.txt` | Python dependencies for the agent. |
| `tests/` | Unit and local integration tests (AWS mocked with moto). |
| `lambda_functions/citypulse/handler.py` | One Lambda that serves all five Gateway tools, dispatched by the `bedrockAgentCoreToolName` in the client context. |
| `lambda_functions/citypulse/tool_schema.json` | Tool definitions for the Gateway's Lambda target. |
| `docs/DEPLOYMENT.md` | How to configure and deploy both parts. |
| `docs/TESTING.md` | Setting up the Gateway and testing a report end to end. |

## Agent tools

| Tool | What it does |
| --- | --- |
| `submit_report` | Looks up the resolution time for the category in the Knowledge Base, halves it and raises severity to high near a school, hospital, clinic or mosque, and writes the report to DynamoDB. |
| `find_nearby_reports` | Geocodes the location within the UAE and returns open (`NEW` or `ESCALATED`) reports of the same category within a radius. |
| `check_report_status` | Returns a report's status, days open, SLA, due date and whether it is overdue. |
| `escalate_report` | Sets a report's status to `ESCALATED`. |
| `send_community_alert` | Publishes a hazard alert to the SNS topic. |

## Demo mode (no AWS needed)

For demos, CityPulse can answer with scripted replies instead of calling AWS. It recognises a few scenarios in English or Arabic (pothole, broken streetlight, overflowing waste, water leak, report status, and a greeting) and treats any attached photo as a pothole report.

```bash
pip install -r app/CityPulseAgent/requirements.txt
run_demo.bat          # Windows
./run_demo.sh         # macOS / Linux
```

Then open http://localhost:8080. Use the **Try the demo photo** button to attach the sample photo (`app/CityPulseAgent/static/demo-pothole.jpg`), or upload your own.

## Run it locally

Python 3.12 or later.

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
pytest                           # no AWS account needed, AWS is mocked
```

Open http://localhost:8080 for the CityPulse chat page (English and Arabic, with photo upload), or call the API directly as below. To talk to the real agent on your machine, with your AWS credentials and the resources from [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) (the tools run in-process, so no Gateway is needed):

```bash
export AWS_REGION=us-west-2 CITYPULSE_LOCAL_TOOLS=1
export PHOTOS_BUCKET=<bucket>    # optional, for photos
cd app/CityPulseAgent
python main.py                   # open http://localhost:8080 in your browser
curl -X POST localhost:8080/invocations -H 'Content-Type: application/json' \
  -d '{"prompt": "There is a big pothole outside Al Safa school", "actor_id": "resident-1"}'
```

See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) to deploy it to AWS.
