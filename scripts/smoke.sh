#!/usr/bin/env bash
# Smoke test a running gateway.  Usage: scripts/smoke.sh BASE_URL API_KEY
# Prints PASS/FAIL per check; exits non-zero if any check fails.
set -u
BASE="${1:-${GATEWAY_URL:-}}"; KEY="${2:-${GATEWAY_API_KEY:-}}"
if [ -z "$BASE" ] || [ -z "$KEY" ]; then echo "usage: $0 BASE_URL API_KEY" >&2; exit 2; fi
BASE="${BASE%/}"; MODEL="${GATEWAY_MODEL:-fast}"; FAILS=0
CURL=(curl -sS --max-time 60)

check() { # name, condition-exit-code
  if [ "$2" -eq 0 ]; then echo "PASS  $1"; else echo "FAIL  $1"; FAILS=$((FAILS+1)); fi
}
status() { "${CURL[@]}" -o /dev/null -w '%{http_code}' "$@" 2>/dev/null; }

[ "$(status "$BASE/health")" = "200" ]; check "GET /health 200" $?
[ "$(status "$BASE/ready")" = "200" ]; check "GET /ready 200" $?
# Anonymous /ready is minimal ({"status": ...}); db/kv/provider detail needs an admin credential.
"${CURL[@]}" "$BASE/ready" 2>/dev/null | grep -q '"status"'; check "GET /ready returns status" $?

out=$("${CURL[@]}" -H "X-API-Key: $KEY" "$BASE/v1/models" 2>/dev/null)
echo "$out" | grep -q '"data"'; check "GET /v1/models returns data list" $?

body="{\"model\":\"$MODEL\",\"messages\":[{\"role\":\"user\",\"content\":\"hello\"}]}"
out=$("${CURL[@]}" -H "X-API-Key: $KEY" -H 'Content-Type: application/json' -d "$body" \
  "$BASE/v1/chat/completions" 2>/dev/null)
echo "$out" | grep -q '"chat.completion"' && echo "$out" | grep -q '"choices"'
check "POST /v1/chat/completions (non-stream)" $?

sbody="{\"model\":\"$MODEL\",\"stream\":true,\"messages\":[{\"role\":\"user\",\"content\":\"hello\"}]}"
out=$("${CURL[@]}" -N -H "X-API-Key: $KEY" -H 'Content-Type: application/json' -d "$sbody" \
  "$BASE/v1/chat/completions" 2>/dev/null)
echo "$out" | grep -q 'data: \[DONE\]'; check "POST /v1/chat/completions (stream) ends with [DONE]" $?

code=$(status -H 'Content-Type: application/json' -d "$body" "$BASE/v1/chat/completions")
out=$("${CURL[@]}" -H 'Content-Type: application/json' -d "$body" "$BASE/v1/chat/completions" 2>/dev/null)
[ "$code" = "401" ] && echo "$out" | grep -q '"error"'; check "unauthenticated request -> 401 error envelope" $?

echo
if [ "$FAILS" -eq 0 ]; then echo "ALL CHECKS PASSED"; else echo "$FAILS CHECK(S) FAILED"; exit 1; fi
