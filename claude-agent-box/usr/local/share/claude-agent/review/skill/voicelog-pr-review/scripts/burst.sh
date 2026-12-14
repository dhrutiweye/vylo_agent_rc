#!/usr/bin/env bash
# burst.sh <n> <jwt-file> <METHOD> <path> [extra curl args...] — fire n identical requests at once
# and print the HTTP-code histogram. For race checks: reset the state, burst, count rows; repeat
# 20+ rounds, because a race that shows once in 25 rounds is still a race.
set -uo pipefail
N="${1:?n}"; J=$(cat "${2:?jwt file}"); M="${3:?method}"; P="${4:?path}"; shift 4
if [ "${PR_STACK_PROJECT:-}" = prreview ]; then DEF_BASE=http://127.0.0.1:28080/web; else DEF_BASE=http://localhost:18080/web; fi
BASE="${BASE:-$DEF_BASE}"
for i in $(seq 1 "$N"); do
  curl -s -o /dev/null -w '%{http_code}\n' -X "$M" "$BASE$P" -H "Authorization: Bearer $J" \
    -H "X-Tenant-Code: ${TENANT:-TE000}" -H "Content-Type: application/json" "$@" &
done | sort | uniq -c | tr -s ' ' | tr '\n' ';'; wait; echo
