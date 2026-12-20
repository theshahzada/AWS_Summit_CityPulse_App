# Testing a CityPulse report end to end

The agent (`app/CityPulseAgent/main.py`) now reaches its five tools through an
AgentCore Gateway. The Gateway exposes the `citypulse` Lambda
(`lambda_functions/citypulse/handler.py`) as MCP tools, and the agent connects
with a Strands `MCPClient` using a Cognito client-credentials token.

```
resident -> AgentCore Runtime (main.py) --MCP + JWT--> Gateway --IAM--> citypulse Lambda -> DynamoDB / KB / SNS
```

All commands are for `us-west-2`.

## 1. Gateway settings the agent reads

Each value can be an env var on the runtime, or an SSM parameter (env wins):

| Env var | SSM parameter | Value |
|---|---|---|
| `GATEWAY_URL` | `/app/workshop/citypulse/gateway-url` | Gateway MCP URL, ends in `/mcp` |
| `GATEWAY_TOKEN_URL` | `/app/workshop/citypulse/cognito-token-url` | `https://<domain>.auth.us-west-2.amazoncognito.com/oauth2/token` |
| `GATEWAY_CLIENT_ID` | `/app/workshop/citypulse/cognito-client-id` | Cognito app client id |
| `GATEWAY_CLIENT_SECRET` or `GATEWAY_CLIENT_SECRET_ARN` | `/app/workshop/citypulse/cognito-client-secret` (SecureString) | app client secret |
| `GATEWAY_SCOPE` (optional) | `/app/workshop/citypulse/cognito-scope` | e.g. `citypulse/invoke` |

If the workshop already gave you a Gateway, just fill these in and skip to step 3.

## 2. Create the Gateway and its Lambda target (if you don't have one)

```python
import boto3, json
ac = boto3.client("bedrock-agentcore-control", region_name="us-west-2")

gw = ac.create_gateway(
    name="citypulse-gateway",
    roleArn="<gateway role that can lambda:InvokeFunction the citypulse Lambda>",
    protocolType="MCP",
    authorizerType="CUSTOM_JWT",
    authorizerConfiguration={"customJWTAuthorizer": {
        "discoveryUrl": "https://cognito-idp.us-west-2.amazonaws.com/<user_pool_id>/.well-known/openid-configuration",
        "allowedClients": ["<cognito app client id>"],
    }},
)
ac.create_gateway_target(
    gatewayIdentifier=gw["gatewayId"],
    name="citypulse",
    targetConfiguration={"mcp": {"lambda": {
        "lambdaArn": "<citypulse Lambda ARN>",
        "toolSchema": {"inlinePayload": json.load(open("lambda_functions/citypulse/tool_schema.json"))},
    }}},
    credentialProviderConfigurations=[{"credentialProviderType": "GATEWAY_IAM_ROLE"}],
)
print(gw["gatewayUrl"])
```

The tools appear to the agent as `citypulse___submit_report` and so on; the Lambda
already strips that prefix.

## 3. Smoke-test the Gateway on its own

```bash
TOKEN=$(curl -s -X POST "$GATEWAY_TOKEN_URL" -u "$GATEWAY_CLIENT_ID:$GATEWAY_CLIENT_SECRET" \
  -H 'Content-Type: application/x-www-form-urlencoded' \
  -d 'grant_type=client_credentials' | jq -r .access_token)

# Should list the 5 tools
curl -s "$GATEWAY_URL" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' | jq '.result.tools[].name'

# Calls the Lambda directly; expect a report_id back
curl -s "$GATEWAY_URL" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"citypulse___submit_report","arguments":{"category":"pothole","description":"Test pothole","severity":"medium","location":"Al Wasl Road","photo_key":"none","resident_id":"tester"}}}' | jq
```

## 4. Deploy and invoke the agent

Runtime role needs, in addition to what it has: `ssm:GetParameter` on
`/app/workshop/citypulse/*` (plus `kms:Decrypt` for the SecureString) or
`secretsmanager:GetSecretValue` on the secret. `requests` and `mcp` must be in
`requirements.txt` (with `strands-agents`, `bedrock-agentcore`, `boto3`).

```bash
cd app/CityPulseAgent
agentcore launch
aws s3 cp pothole.jpg s3://$PHOTOS_BUCKET/test/pothole.jpg

agentcore invoke '{"prompt":"There is a big pothole here","photo_key":"test/pothole.jpg","actor_id":"resident-1"}' --session-id test-session-0000000000000000000001
# Agent should ask you to confirm the location. Same session id:
agentcore invoke '{"prompt":"Yes, Al Wasl Road near Safa Park","actor_id":"resident-1"}' --session-id test-session-0000000000000000000001
```

## 5. What to check

- Reply contains a report id and expected resolution date.
- DynamoDB: `aws dynamodb get-item --table-name <reports table> --key '{"report_id":{"S":"<id>"}}'`
- Agent logs (CloudWatch, `/aws/bedrock-agentcore/runtimes/...`) show calls to `citypulse___submit_report` then `citypulse___find_nearby_reports`.
- Lambda logs show one invocation per tool call.
- For a hazard (e.g. "open manhole near a school"), the SNS topic subscriber gets an EN + AR alert, and the report has severity high and `[VULNERABLE ZONE ESCALATION]`.
- Escalation: put an item with `reported_date` 30 days ago, then ask "what's the status of R-...?". Status should become `ESCALATED`.

## Lambda notes

`handler.py` was updated separately: reports now store location and lat/lon,
`report_id` is date + random suffix, and geocoding uses `geo-places` `geocode`
restricted to the UAE. The Lambda role needs `geo-places:Geocode`.
