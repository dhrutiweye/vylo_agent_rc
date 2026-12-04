#!/usr/bin/env bash
# login.sh <email> <jwt-out-file> — email-code login on TE000 through local heimdall.
# A new address is signed up as an individual (USER persona), exactly as the app does.
# The token goes to the file and is never printed; only its persona and tenant are.
set -euo pipefail
if [ "${PR_STACK_PROJECT:-}" = prreview ]; then REDIS=prreview-redis-1; DEF_UMS=http://127.0.0.1:28082/ums   # the shared review box
else REDIS=vylo-dev-redis-1; DEF_UMS=http://localhost:18082/ums; fi
E="${1:?email}"; OUT="${2:?jwt output file}"; UMS="${UMS:-$DEF_UMS}"; T="${TENANT:-TE000}"
docker exec "$REDIS" redis-cli -n 1 DEL "heimdall:otp:cooldown:$T:$E" >/dev/null
curl -s -o /dev/null -X POST "$UMS/api/auth/otp/send" -H "Content-Type: application/json" -H "X-Tenant-Code: $T" -d "{\"email\":\"$E\"}"
OTP=$(docker exec "$REDIS" redis-cli -n 1 GET "heimdall:otp:code:$T:$E" | tr -d '"\r')
[ -n "$OTP" ] || { echo "login: no code issued for $E (check heimdall's log)" >&2; exit 1; }
curl -s -X POST "$UMS/api/auth/login" -H "Content-Type: application/json" -H "X-Tenant-Code: $T" \
  -d "{\"email\":\"$E\",\"authProvider\":\"EMAIL_OTP\",\"otp\":\"$OTP\"}" | python3 -c '
import sys, json, base64
out = sys.argv[1]; r = json.load(sys.stdin); tok = (r.get("data") or {}).get("jwtToken")
if not tok:
    sys.exit("login failed: %s" % {k: v for k, v in r.items() if k != "data"})
open(out, "w").write(tok)
p = tok.split(".")[1]; p += "=" * (-len(p) % 4)
c = json.loads(base64.urlsafe_b64decode(p)).get("payload", {})
print("logged in: persona=%s tenant=%s" % (c.get("personaType"), c.get("tenantCode")))
' "$OUT"
