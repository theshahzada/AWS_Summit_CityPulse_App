# AWS Summit CityPulse App

**A bilingual (English / Arabic) AI assistant that lets Dubai residents report city problems in seconds, from a photo or a short message.**

![Team 6 receiving the 3rd place award at the AWS Summit AI Hackathon Dubai 2026](docs/images/aws-summit-dubai-award.jpg)

## 🏆 3rd place, AWS Summit AI Hackathon Dubai 2026

CityPulse was built by **Team 6** at the **AWS Summit AI Hackathon Dubai 2026**, held at the Dubai World Trade Centre, and won **3rd place**. The team built the agent on Amazon Bedrock AgentCore and demonstrated a resident reporting a real street hazard with a photo, in English and in Arabic.

## What CityPulse does

Potholes, broken streetlights, overflowing bins and water leaks are easy to spot and annoying to report. With CityPulse, a resident simply snaps a photo or types a sentence. The AI agent then:

1. **Understands the problem.** It looks at the photo and the message to work out the category (pothole, streetlight, waste, water leak) and how serious it is.
2. **Files a report with the municipality,** with a report number and an expected fix date taken from the municipality's service levels.
3. **Prioritises vulnerable places.** Problems near schools, hospitals, clinics and mosques are raised to high severity and get half the usual repair time.
4. **Spots duplicates.** It finds open reports of the same kind nearby, so crews can fix them in one visit.
5. **Follows up.** Residents can ask about a report, and overdue reports are escalated automatically.
6. **Warns the neighbourhood.** For safety hazards it sends a community alert in both English and Arabic.

### Demo photo

This is the sample city problem used in the demo: a deep pothole with a traffic cone on a residential street. Attach it in the app (or click **Try the demo photo**) and CityPulse recognises the pothole, files a high-severity report because it is outside a school, links a nearby duplicate and alerts residents.

![Demo photo: a pothole with a traffic cone on a Dubai street](app/CityPulseAgent/static/demo-pothole.jpg)

### The app

| English | العربية |
| --- | --- |
| ![CityPulse chat in English](docs/images/chat-english.png) | ![CityPulse chat in Arabic](docs/images/chat-arabic.png) |

## Quick start: run the demo

The demo needs no AWS account. It uses ready-made answers for a pothole, broken streetlight, overflowing waste, water leak, report status and a greeting, in English or Arabic.

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows  (macOS/Linux: source .venv/bin/activate)
pip install -r requirements-dev.txt
run_demo.bat                       # Windows  (macOS/Linux: ./run_demo.sh)
```

Then open http://localhost:8080, switch between **English** and **العربية**, and attach a photo or click **Try the demo photo**.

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

## Run it with AWS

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
