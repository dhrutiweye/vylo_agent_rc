#!/usr/bin/env bash
# api.sh <jwt-file> <METHOD> <path> [extra curl args...]
#   BASE=http://localhost:18080/web (default; :18090/web is the baseline, :18081/admin is admin)
#   With PR_STACK_PROJECT=prreview (the review box) the default is http://127.0.0.1:28080/web, baseline :28090, admin :28081.
#   PICK=data.desktop   print only that JSON path ("<ABSENT>" when the key is missing)
# Prints one line: METHOD path -> HTTP code, seconds, then the body (or the picked value).
# Example: PICK=data.desktop api.sh /tmp/jwt GET /api/v1/info -H 'X-APP-PLATFORM: mac'
set -uo pipefail
J=$(cat "${1:?jwt file}"); M="${2:?method}"; P="${3:?path}"; shift 3
if [ "${PR_STACK_PROJECT:-}" = prreview ]; then DEF_BASE=http://127.0.0.1:28080/web; else DEF_BASE=http://localhost:18080/web; fi
BASE="${BASE:-$DEF_BASE}"; TMP=$(mktemp)
META=$(curl -s --max-time "${MAX_TIME:-150}" -o "$TMP" -w '%{http_code} %{time_total}s' -X "$M" "$BASE$P" \
  -H "Authorization: Bearer $J" -H "X-Tenant-Code: ${TENANT:-TE000}" -H "Content-Type: application/json" "$@")
PICK="${PICK:-}" python3 - "$TMP" "$M $P -> $META" <<'PY'
import sys, json, os
body = open(sys.argv[1]).read(); head = sys.argv[2]; pick = os.environ.get("PICK", "")
try:
    d = json.loads(body)
except Exception:
    print(head, "| non-JSON:", body[:300]); sys.exit()
if pick:
    cur = d
    for k in pick.split("."):
        if isinstance(cur, dict) and k in cur: cur = cur[k]
        else: cur = "<ABSENT>"; break
    print(head, "|", pick, "=", json.dumps(cur) if cur != "<ABSENT>" else cur)
else:
    print(head, "|", json.dumps(d)[:1500])
PY
rm -f "$TMP"
