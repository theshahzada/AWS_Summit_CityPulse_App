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
| `app/CityPulseAgent/requirements.txt` | Python dependencies for the agent. |
| `lambda_functions/citypulse/handler.py` | One Lambda that serves all five Gateway tools, dispatched by the `bedrockAgentCoreToolName` in the client context. |
| `lambda_functions/citypulse/tool_schema.json` | Tool definitions for the Gateway's Lambda target. |
| `docs/DEPLOYMENT.md` | How to configure and deploy both parts. |
| `docs/TESTING.md` | Setting up the Gateway and testing a report end to end. |

## Agent tools

| Tool | What it does |
| --- | --- |
| `submit_report` | Looks up the resolution time for the category in the Knowledge Base, halves it and raises severity to high near a school, hospital, clinic or mosque, and writes the report to DynamoDB. |
| `find_nearby_reports` | Geocodes the location within the UAE and returns open (`NEW` or `ESCALATED`) reports of the same category within a radius. |
| `check_report_status` | Returns a report's status, days open and SLA. |
| `escalate_report` | Sets a report's status to `ESCALATED`. |
| `send_community_alert` | Publishes a hazard alert to the SNS topic. |

See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) to deploy it.
