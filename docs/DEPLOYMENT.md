# Deploying CityPulse

Everything runs in `us-west-2`. There are two parts to deploy: the tool Lambda, and the agent on AgentCore Runtime. The Lambda is exposed to the agent as tools through an AgentCore Gateway.

## 1. Shared resources

Create these first (console, CloudFormation or CDK, whichever the workshop account uses):

| Resource | Notes |
| --- | --- |
| DynamoDB table | Partition key `report_id` (String). |
| Bedrock Knowledge Base | Documents that state the resolution time in days for each issue category. The Lambda takes the first number in the KB's answer, and falls back to 7 days. |
| SNS topic | Community alerts. Subscribe the phone numbers or emails that should receive them. |
| S3 bucket | Holds residents' photos. The client uploads the photo and passes its key to the agent as `photo_key`. |
| AgentCore Memory | Short-term memory for each resident's session. Note its ID. |

### SSM parameters read by the Lambda

Each one can be overridden with the environment variable in brackets.

| Parameter | Value |
| --- | --- |
| `/app/workshop/citypulse/reports-table` (`REPORTS_TABLE`) | DynamoDB table name |
| `/app/workshop/citypulse/knowledge-base-id` (`KNOWLEDGE_BASE_ID`) | Knowledge Base ID |
| `/app/workshop/citypulse/alerts-topic-arn` (`ALERTS_TOPIC_ARN`) | SNS topic ARN |

## 2. Tool Lambda (`lambda_functions/citypulse/handler.py`)

- Runtime: Python 3.12 (boto3 is included in the runtime, no extra packages needed).
- Handler: `handler.handler`.
- Timeout: at least 30 seconds, since `submit_report` calls the Knowledge Base.
- Environment variable (optional): `BEDROCK_MODEL_ID`, the model the Knowledge Base uses to answer. A model ARN, a foundation model id, or an inference profile id (default `us.anthropic.claude-sonnet-4-6`) all work; ids are turned into ARNs automatically.
- If the Knowledge Base call fails, the report is still filed with a 7-day SLA.

The execution role needs:

- `ssm:GetParameter` on `/app/workshop/*`
- `dynamodb:PutItem`, `GetItem`, `UpdateItem`, `Scan` on the reports table
- `bedrock:RetrieveAndGenerate`, `bedrock:Retrieve` and `bedrock:InvokeModel` for the Knowledge Base and its model
- `geo-places:Geocode` (Amazon Location, used to geocode locations inside the UAE)
- `sns:Publish` on the alerts topic

Package and deploy:

```bash
cd lambda_functions/citypulse
zip ../citypulse.zip handler.py
aws lambda update-function-code --function-name citypulse-tools \
  --zip-file fileb://../citypulse.zip --region us-west-2
```

### Register the tools on an AgentCore Gateway

Add the Lambda as a Gateway target using `lambda_functions/citypulse/tool_schema.json`. The Gateway passes the tool name in the Lambda client context as `<target>___<tool>`, and the handler keeps only the part after the last `___`. See [TESTING.md](TESTING.md) for the full Gateway and Cognito setup.

## 3. Agent (`app/CityPulseAgent/main.py`)

Environment variables:

| Variable | Value |
| --- | --- |
| `PHOTOS_BUCKET` | S3 bucket with residents' photos |
| `MEMORY_ID` | AgentCore Memory ID (optional; without it the agent has no memory between turns) |
| `AGENT_MODEL_ID` | Bedrock model or inference profile for the agent (default `us.anthropic.claude-sonnet-4-6`) |
| `GATEWAY_URL`, `GATEWAY_TOKEN_URL`, `GATEWAY_CLIENT_ID`, `GATEWAY_CLIENT_SECRET` (or `_ARN`), `GATEWAY_SCOPE` | Gateway endpoint and Cognito credentials. Each can instead come from SSM under `/app/workshop/citypulse/`; see [TESTING.md](TESTING.md). |

The runtime role needs `s3:GetObject` on the photos bucket, the AgentCore Memory permissions, `bedrock:InvokeModel` for the agent's model, `ssm:GetParameter` on `/app/workshop/citypulse/*` (if you use SSM for the Gateway settings), and `secretsmanager:GetSecretValue` (if you use `GATEWAY_CLIENT_SECRET_ARN`).

Deploy with the AgentCore starter toolkit (check the current AgentCore docs, as the CLI changes often):

```bash
cd app/CityPulseAgent
pip install bedrock-agentcore-starter-toolkit
agentcore configure -e main.py --region us-west-2
agentcore launch --env PHOTOS_BUCKET=<bucket> --env MEMORY_ID=<memory-id>
agentcore invoke '{"prompt": "There is a big pothole outside Al Safa school", "actor_id": "resident-1"}'
```

Payload fields: `prompt` (text), `photo_key` (optional S3 key; JPEG, PNG, GIF or WebP) or `photo_base64` (an uploaded photo as base64 or a data URL, up to 3.75 MB; saved to `PHOTOS_BUCKET` under `uploads/` when that is set), `language` (`en` or `ar`, optional), `actor_id` (resident ID, used for memory).

The runtime role also needs `s3:PutObject` on `uploads/*` in the photos bucket for uploaded photos.
