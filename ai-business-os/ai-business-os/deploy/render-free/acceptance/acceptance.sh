#!/usr/bin/env bash
# Black-box acceptance checks for a deployed NexusOS API (no DB access needed).
#   acceptance.sh https://<api-host>              smoke: health, readiness, headers, CORS
#   acceptance.sh https://<api-host> --tenants    + registers two throwaway companies and
#                                                 proves cross-tenant reads are refused
#                                                 (STAGING ONLY - it writes data)
# Rate limits, refresh race and browser login are separate steps (RUNBOOK §Acceptance).
set -u
API="${1:?usage: acceptance.sh https://api-host [--tenants]}"; API="${API%/}"; MODE="${2:-}"
ORIGINS="${ACCEPT_ORIGINS:-https://nexuops.com https://nexus-os-omega-two.vercel.app}"
pass=0; fail=0
ok() { echo "PASS  $1"; pass=$((pass+1)); }; ko() { echo "FAIL  $1"; fail=$((fail+1)); }
chk() { if [ "$2" = "$3" ]; then ok "$1 ($2)"; else ko "$1: expected [$3] got [$2]"; fi; }
code() { curl -s -m 20 -o /dev/null -w '%{http_code}' "$@"; }

chk "liveness /api/v1/health" "$(code "$API/api/v1/health")" 200
chk "readiness /api/v1/ready (database)" "$(code "$API/api/v1/ready")" 200
h="$(curl -s -m 20 -D - -o /dev/null "$API/api/v1/health" | tr -d '\r' | tr 'A-Z' 'a-z')"
echo "$h" | grep -q '^strict-transport-security: max-age=' && ok "HSTS header" || ko "HSTS header missing (HSTS_ENABLED=true?)"
echo "$h" | grep -q '^x-content-type-options: nosniff' && ok "X-Content-Type-Options" || ko "X-Content-Type-Options"
echo "$h" | grep -q '^x-frame-options: deny' && ok "X-Frame-Options" || ko "X-Frame-Options"
echo "$h" | grep -q '^x-request-id:' && ok "X-Request-ID" || ko "X-Request-ID"
echo "$h" | grep -q '^server: uvicorn' && echo "INFO  server header discloses uvicorn (cosmetic)"
for o in $ORIGINS; do
  r="$(curl -s -m 20 -D - -o /dev/null -X OPTIONS "$API/api/v1/auth/login" -H "Origin: $o" \
       -H 'Access-Control-Request-Method: POST' -H 'Access-Control-Request-Headers: content-type,authorization' | tr -d '\r')"
  chk "CORS preflight $o" "$(echo "$r" | awk 'NR==1{print $2}')/$(echo "$r" | grep -i '^access-control-allow-origin:' | awk '{print $2}')" "200/$o"
done
chk "CORS preflight from foreign origin refused" "$(code -X OPTIONS "$API/api/v1/auth/login" -H 'Origin: https://evil.example' -H 'Access-Control-Request-Method: POST')" 400
chk "unauthenticated /auth/me" "$(code "$API/api/v1/auth/me")" 401
chk "invalid login is 401 (not 500: DB reachable)" "$(code -X POST "$API/api/v1/auth/login" -H 'Content-Type: application/json' -d '{"companySlug":"acceptance-none","email":"nobody@example.com","password":"not-a-real-password-1"}')" 401

if [ "$MODE" = "--tenants" ]; then
  reg() { curl -s -m 20 -X POST "$API/api/v1/auth/register" -H 'Content-Type: application/json' \
    -d "{\"companyName\":\"Acceptance $1 $RANDOM\",\"firstName\":\"A\",\"lastName\":\"T\",\"email\":\"accept-$1-$RANDOM$RANDOM@example.com\",\"password\":\"Str0ng!Passw0rd-$RANDOM\"}" \
    | python3 -c 'import json,sys; d=json.load(sys.stdin)["data"]; print((d.get("tokens") or d)["accessToken"])'; }
  A="$(reg a)"; B="$(reg b)"
  [ -n "$A" ] && [ -n "$B" ] && ok "registered two throwaway tenants" || ko "tenant registration"
  cid="$(curl -s -m 20 -X POST "$API/api/v1/crm/customers" -H "Authorization: Bearer $A" -H 'Content-Type: application/json' \
         -d '{"companyName":"Tenant A secret customer"}' | python3 -c 'import json,sys; print(json.load(sys.stdin)["data"]["id"])')"
  chk "tenant A reads own customer" "$(code "$API/api/v1/crm/customers/$cid" -H "Authorization: Bearer $A")" 200
  chk "tenant B cannot read tenant A customer" "$(code "$API/api/v1/crm/customers/$cid" -H "Authorization: Bearer $B")" 404
  chk "tenant B cannot update tenant A customer" "$(code -X PATCH "$API/api/v1/crm/customers/$cid" -H "Authorization: Bearer $B" -H 'Content-Type: application/json' -d '{"companyName":"pwned"}')" 404
  n="$(curl -s -m 20 "$API/api/v1/crm/customers" -H "Authorization: Bearer $B" | python3 -c 'import json,sys; d=json.load(sys.stdin)["data"]; items=d if isinstance(d,list) else d.get("items",[]); print(sum(1 for c in items if c.get("companyName")=="Tenant A secret customer"))')"
  chk "tenant B list does not contain tenant A data" "$n" 0
fi
echo "acceptance: passed=$pass failed=$fail"; [ "$fail" -eq 0 ]
