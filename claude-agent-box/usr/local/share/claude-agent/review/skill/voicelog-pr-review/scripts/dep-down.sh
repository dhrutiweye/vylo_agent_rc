#!/usr/bin/env bash
# dep-down.sh <container> -- <command...>
# Stops one dependency, runs the command (usually one api.sh call), and ALWAYS starts the
# dependency again, even if the command fails or is interrupted. Use it to measure what a
# request does when Mongo / Postgres / Redis / heimdall / Kafka / stt is unreachable.
# Use `docker stop`, not `docker pause`: a paused container keeps sockets open, so the request
# just hangs until it is unpaused, which measures nothing useful.
set -uo pipefail
C="${1:?container}"; shift; [ "${1:-}" = "--" ] && shift
# Box mode (the shared review box): only the review stack's own containers, never a colleague's.
if [ "${PR_STACK_PROJECT:-}" = prreview ]; then
  case "$C" in prreview-*) ;; *) echo "dep-down: box mode only touches prreview-* containers (got '$C')" >&2; exit 1;; esac
fi
restore() { docker start "$C" >/dev/null 2>&1; for i in $(seq 1 30); do
  s=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$C" 2>/dev/null)
  [ "$s" = healthy ] || [ "$s" = running ] && break; sleep 2; done; echo "[dep-down] $C restarted ($s)"; }
trap restore EXIT
docker stop "$C" >/dev/null && echo "[dep-down] $C stopped"
"$@"
