#!/usr/bin/env bash
# Usage: GATEWAY_URL=https://... GATEWAY_API_KEY=sk-gw-... ./curl.sh
set -euo pipefail
: "${GATEWAY_URL:?}" "${GATEWAY_API_KEY:?}"
MODEL="${GATEWAY_MODEL:-fast}"
H=(-H "X-API-Key: $GATEWAY_API_KEY" -H "Content-Type: application/json")

echo "== models"
curl -sS "${H[@]}" "$GATEWAY_URL/v1/models"

echo; echo "== chat"
curl -sS -i "${H[@]}" "$GATEWAY_URL/v1/chat/completions" \
  -d "{\"model\":\"$MODEL\",\"messages\":[{\"role\":\"user\",\"content\":\"Say hi\"}]}"

echo; echo "== stream"
curl -sS -N "${H[@]}" "$GATEWAY_URL/v1/chat/completions" \
  -d "{\"model\":\"$MODEL\",\"stream\":true,\"messages\":[{\"role\":\"user\",\"content\":\"Count to 3\"}]}"

echo; echo "== PII demo (email + card number get redacted)"
curl -sS "${H[@]}" "$GATEWAY_URL/v1/chat/completions" \
  -d "{\"model\":\"$MODEL\",\"gateway\":{\"pii_mode\":\"redact\"},\"messages\":[{\"role\":\"user\",\"content\":\"Email jane.doe@example.com about card 4111 1111 1111 1111\"}]}"
echo
