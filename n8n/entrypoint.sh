#!/bin/sh
# Create credentials from environment variables, import and publish the workflow, start n8n.
set -eu
umask 077
creds="$(mktemp)"
trap 'rm -f "$creds"' EXIT

CREDS_FILE="$creds" node -e '
const { env } = process;
const header = (id, name, headerName, value) =>
  ({ id, name, type: "httpHeaderAuth", data: { name: headerName, value } });
require("fs").writeFileSync(env.CREDS_FILE, JSON.stringify([
  { id: "caWebhookJwt0001", name: "Backend webhook JWT", type: "jwtAuth",
    data: { keyType: "passphrase", secret: env.N8N_WEBHOOK_JWT_SECRET, algorithm: "HS256" } },
  header("caBackendToken01", "Backend service token", "X-Service-Token", env.INTERNAL_SERVICE_TOKEN),
  header("caGeminiApiKey01", "Gemini API key", "x-goog-api-key", env.GEMINI_API_KEY || "not-configured"),
]));'

n8n import:credentials --input="$creds"
rm -f "$creds"
n8n import:workflow --input=/setup/workflows/competitive-analysis.json
n8n publish:workflow --id=competitiveAnlys

unset GEMINI_API_KEY N8N_WEBHOOK_JWT_SECRET INTERNAL_SERVICE_TOKEN
exec n8n start
