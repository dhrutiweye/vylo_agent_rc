#!/usr/bin/env bash
# av-chat.sh — Level 2: the PR's vylo_chat API on the review box's voiceLog master stack, against a real model
# (only through the review proxy). Needs the box env: PR_STACK_PROJECT=prreview, PR_REVIEW_WORK, AV_LLM_BASE_URL,
# AV_LLM_USAGE_LOG, VL_MASTER_DIR.
#   up <src-root> <tag> [KEY=VAL ...]   master stack (if not up), chat postgres, build, migrate, api, login
#   ask [--thread <id>] "<question>" [capability]   one question (default ask_my_memory); prints thread_id=<id>,
#                                       answer.ready + ms. --thread continues that thread (multi-turn)
#   script <path> [args...]             run a PR script from apps/vylo_chat inside the built image
#   usage                               model calls, tokens and stand-ins from the proxy's usage log
#   down                                remove the api, the chat postgres and the prreview-vylo-chat images
# The API is on http://127.0.0.1:28058. `up` builds an image: run it in the background and poll, like up-dir.
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
die() { echo "av-chat: $*" >&2; exit "${2:-1}"; }
[ "${PR_STACK_PROJECT:-}" = prreview ] || die "needs PR_STACK_PROJECT=prreview (the review box stack is not on)" 2
[ -n "${AV_LLM_BASE_URL:-}" ] || die "needs AV_LLM_BASE_URL (no model proxy for this run)" 2
WORK="${PR_REVIEW_WORK:?PR_REVIEW_WORK}"; mkdir -p "$WORK"
STATE="$WORK/av-chat.state"; LABEL="com.docker.compose.project=prreview"
API=prreview-vylo-chat-api; PG=prreview-vylo-chat-postgres; BASE=http://127.0.0.1:28058
DBURL=postgresql://vylo:vylo@vylo-chat-postgres:5432/vylo_chat

state() { sed -n "s/^$1=//p" "$STATE" 2>/dev/null | head -1; }
need_state() { [ -f "$STATE" ] || die "no state: run 'av-chat.sh up' first"; TAG=$(state tag); SRC=$(state src); }
wait_for() {  # <tries> <cmd...>
  local n=$1 i; shift; for ((i=0;i<n;i++)); do "$@" >/dev/null 2>&1 && return 0; sleep 2; done; return 1
}

cmd_up() {
  local src="${1:-}" tag="${2:-}"; [ -d "$src/apps/vylo_chat" ] && [ -n "$tag" ] || die "usage: up <src-root> <tag> [KEY=VAL ...]" 2
  src=$(cd "$src" && pwd)   # absolute: nothing below depends on the cwd
  shift 2
  case "$tag" in *[!A-Za-z0-9_.-]*) die "tag must be letters, digits, . _ -" 2;; esac
  local extra=() kv k
  for kv in "$@"; do
    k=${kv%%=*}
    [[ "$kv" == *=* && "$k" =~ ^ASK_[A-Z0-9_]+$ ]] || die "setting '$k' refused: only ASK_* flags can be set (KEY=VAL)" 2
    [ "$k" != ASK_QUESTIONS_PER_HOUR ] || die "ASK_QUESTIONS_PER_HOUR is fixed by the harness and cannot be set" 2
    extra+=(-e "$kv")
  done
  # Reuse the voiceLog stack only when it IS the master build and admin is healthy; anything else (a leftover PR
  # build, a half-dead stack) is replaced, so Level 2 never runs on another PR's voiceLog.
  if [ "$(docker inspect -f '{{.Config.Image}}' prreview-admin-1 2>/dev/null)" != prreview-voicelog-admin:master ] \
     || ! curl -sf --max-time 5 http://127.0.0.1:28081/admin/actuator/health >/dev/null 2>&1; then
    [ -d "${VL_MASTER_DIR:-}" ] || die "master stack is not up and VL_MASTER_DIR is not a directory"
    "$HERE/pr-stack.sh" down-all || die "could not take down the old stack"
    "$HERE/pr-stack.sh" up-dir "$VL_MASTER_DIR" master || die "voiceLog master stack did not start"
  fi
  if [ -z "$(docker ps -q --filter "name=^$PG\$" 2>/dev/null)" ]; then
    docker rm -f "$PG" >/dev/null 2>&1
    docker run -d --name "$PG" --label "$LABEL" --network prreview-net --network-alias vylo-chat-postgres --memory 512m --pids-limit 512 \
      -e POSTGRES_USER=vylo -e POSTGRES_PASSWORD=vylo -e POSTGRES_DB=vylo_chat postgres:16-alpine >/dev/null || die "chat postgres did not start"
    wait_for 30 docker exec "$PG" pg_isready -U vylo -d vylo_chat || die "chat postgres did not become ready"
  fi
  local img="prreview-vylo-chat:$tag" blog="$WORK/av-chat-build.log"
  docker build -q --label claude-review.build=1 -f "$src/apps/vylo_chat/Dockerfile" -t "$img" "$src" >"$blog" 2>&1 || { tail -n 20 "$blog" >&2; die "image build failed"; }
  local envs=(-e "DATABASE_URL=$DBURL" -e REDIS_URL=redis://prreview-redis-1:6379/5 -e VYLO_ADMIN=http://prreview-admin-1:8080/admin
    -e VYLO_AUTH_MODE=introspect -e VYLO_CHAT_RESPONDER=agent -e WORKER_IN_PROCESS=true -e ASK_TENANTS= -e ASK_TESTING_CHIPS=true
    -e ASK_QUESTIONS_PER_HOUR=200 -e DAILY_COST_CAP_USD=5 -e RUN_MAX_COST_USD=0.75
    -e ANTHROPIC_API_KEY=via-review-proxy -e "ANTHROPIC_BASE_URL=$AV_LLM_BASE_URL"
    -e "LITELLM_BASE_URL=$AV_LLM_BASE_URL" -e LITELLM_API_KEY=via-review-proxy
    -e VYLO_CHAT_DEFAULT_MODEL=sonnet -e LANGSMITH_TRACING=false)
  docker run --rm --label "$LABEL" --network prreview-net --memory 512m --pids-limit 512 "${envs[@]}" -e MIGRATE_RUN_ALEMBIC=true \
    "$img" python -m vylo_chat.store.migrate >"$WORK/av-chat-migrate.log" 2>&1 || { tail -n 20 "$WORK/av-chat-migrate.log" >&2; die "migrate failed"; }
  docker rm -f "$API" >/dev/null 2>&1
  docker run -d --name "$API" --label "$LABEL" --network prreview-net --memory 1g --pids-limit 512 -p 127.0.0.1:28058:8080 \
    "${envs[@]}" "${extra[@]+"${extra[@]}"}" "$img" >/dev/null || die "api did not start"
  printf 'tag=%s\nsrc=%s\n' "$tag" "$src" >"$STATE"
  wait_for 45 curl -sf --max-time 5 "$BASE/api/v1/health" || { docker logs --tail 30 "$API" >&2; die "chat api did not become healthy"; }
  ( umask 077; "$HERE/login.sh" "pr${tag}-a@example.test" "$WORK/chat-jwt" ) || die "login failed"   # the token file is the user's alone
  echo "av-chat: ready. api $BASE (image $img)"
}

cmd_ask() {
  local thread=""
  if [ "${1:-}" = --thread ]; then thread="${2:-}"; [ -n "$thread" ] || die "usage: ask [--thread <id>] \"<question>\" [capability]" 2; shift 2; fi
  case "$thread" in *[!A-Za-z0-9_-]*) die "thread id must be letters, digits, - _" 2;; esac
  local q="${1:-}" cap="${2:-ask_my_memory}"; [ -n "$q" ] || die "usage: ask [--thread <id>] \"<question>\" [capability]" 2
  [ -s "$WORK/chat-jwt" ] || die "no login: run 'av-chat.sh up' first"
  AV_BASE="$BASE" AV_JWT="$WORK/chat-jwt" AV_THREAD="$thread" python3 - "$q" "$cap" <<'PY'
import json, os, sys, time, urllib.request
base, q, cap = os.environ["AV_BASE"], sys.argv[1], sys.argv[2]
tok = open(os.environ["AV_JWT"]).read().strip()
H = {"Authorization": "Bearer " + tok, "Content-Type": "application/json", "X-Tenant-Code": "TE000"}
def post(path, body):
    r = urllib.request.Request(base + path, json.dumps(body).encode(), H, method="POST")
    return json.load(urllib.request.urlopen(r, timeout=30))
def unwrap(d):
    return d.get("data", d) if isinstance(d, dict) and isinstance(d.get("data"), dict) else d
t0 = time.time()
try:
    tid = os.environ.get("AV_THREAD") or unwrap(post("/api/v1/threads", {"scope": {"type": "MEMORY"}}))["id"]
    print("thread_id=%s" % tid, flush=True)
    th = {"id": tid}
    run = unwrap(post("/api/v1/threads/%s/runs" % th["id"], {"capability": cap, "message": q}))
    rid = run.get("id") or run.get("run_id")
    req = urllib.request.Request("%s/api/v1/threads/%s/runs/%s/stream" % (base, th["id"], rid),
                                 headers=dict(H, Accept="text/event-stream"))
    ev = None
    with urllib.request.urlopen(req, timeout=240) as resp:
        for raw in resp:
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if line.startswith("event:"):
                ev = line[6:].strip()
            elif line.startswith("data:"):
                data = line[5:].strip()
                if ev == "answer.ready":
                    print(data); print("elapsed_ms=%d" % int((time.time() - t0) * 1000)); sys.exit(0)
                if ev in ("error", "run.failed"):
                    print("%s: %s" % (ev, data[:500])); sys.exit(1)
except Exception as e:
    print("ask failed: %s: %s" % (type(e).__name__, str(e)[:300])); sys.exit(1)
print("ask failed: stream ended without answer.ready"); sys.exit(1)
PY
}

cmd_script() {
  local path="${1:-}"; [ -n "$path" ] || die "usage: script <path-in-apps/vylo_chat> [args...]" 2
  shift; need_state
  [ -s "$WORK/chat-jwt" ] || die "no login: run 'av-chat.sh up' first"
  local ef; ef=$(mktemp "$WORK/av-env.XXXXXX"); chmod 600 "$ef"
  # Expanded now, not when the trap fires: the local is gone by the time the EXIT trap runs (set -u).
  trap "rm -f '$ef'" EXIT INT TERM HUP
  printf 'VYLO_EVAL_TOKEN=%s\nDATABASE_URL=%s\n' "$(tr -d '\r\n' <"$WORK/chat-jwt")" "$DBURL" >"$ef"
  # The app's files go in on stdin, not as a bind mount: the image runs as its own user (uid 10001 in vylo_chat's
  # Dockerfile), which cannot read the review user's private run folder (seen on the box: "Permission denied").
  tar -C "$SRC/apps/vylo_chat" -cf - . | docker run -i --rm --label "$LABEL" --memory 1g --pids-limit 512 \
    --network "container:$API" --env-file "$ef" -w /tmp "prreview-vylo-chat:$TAG" \
    sh -c 'mkdir -p /tmp/eval && tar -xf - -C /tmp/eval && cd /tmp/eval && { python -c "import yaml" 2>/dev/null || pip install -q --user pyyaml >/dev/null 2>&1; } && exec python "$@"' _ \
    "$path" --base-url http://localhost:8080 --db-url "$DBURL" "$@"
  local rc=$?; rm -f "$ef"; return $rc
}

cmd_usage() {
  [ -s "${AV_LLM_USAGE_LOG:-}" ] || { echo "av-chat: no model calls logged yet"; return 0; }
  python3 - "$AV_LLM_USAGE_LOG" <<'PY'
import json, sys, collections
# USD per million tokens (input, output). An estimate: the staging gateway bills what it bills.
RATES = {"bedrock-global-anthropic-claude-sonnet-4-6": (3, 15), "claude-sonnet-4-6": (3, 15),
         "claude-sonnet-5": (3, 15), "bedrock-global-anthropic-claude-sonnet-5": (3, 15),
         "bedrock-global-anthropic-claude-haiku-4-5": (1, 5), "claude-haiku-4-5": (1, 5)}
g = collections.defaultdict(lambda: [0, 0, 0, 0, False])
for line in open(sys.argv[1]):
    try: r = json.loads(line)
    except ValueError: continue
    k = (r.get("requested") or "?", r.get("upstream") or "-")
    v = g[k]; v[0] += 1; v[1] += int(r.get("input_tokens") or 0); v[2] += int(r.get("output_tokens") or 0)
    v[3] += int(r.get("ms") or 0); v[4] = v[4] or bool(r.get("substituted"))
print("requested -> upstream | calls | input tok | output tok | avg ms | stand-in | est. cost (estimate)")
total = 0.0; unknown = False
for (a, b), v in sorted(g.items()):
    rate = RATES.get(b) or RATES.get(a)
    if rate:
        c = (v[1] * rate[0] + v[2] * rate[1]) / 1e6; total += c; cs = "$%.4f" % c
    else:
        unknown = True; cs = "no rate"
    print("%s -> %s | %d | %d | %d | %d | %s | %s" % (a, b, v[0], v[1], v[2], v[3] // max(v[0], 1),
          "STAND-IN, not prod's model" if v[4] else "same model", cs))
print("estimated total: $%.4f%s (estimate from a small rate table)" % (total, " plus models with no rate" if unknown else ""))
st = collections.Counter(); fl = collections.Counter()
for line in open(sys.argv[1]):
    try: r = json.loads(line)
    except ValueError: continue
    s_ = r.get("status")
    if s_ is not None and s_ != 200: st[s_] += 1
    for f in ("refused", "upstream_error", "client_disconnected"):
        if r.get(f): fl[f] += 1
print("non-200 rows by status: %s" % (", ".join("%s x%d" % kv for kv in sorted(st.items(), key=lambda kv: str(kv[0]))) or "none"))
print("rows flagged: %s" % (", ".join("%s x%d" % (f, fl[f]) for f in ("refused", "upstream_error", "client_disconnected")) ))
print("note: non-200 and refused/upstream_error/client_disconnected rows are proxy or harness limits (ceiling, upstream down), never PR findings; a case that hit one was not measured.")
PY
}

cmd_down() {
  docker rm -fv "$API" "$PG" >/dev/null 2>&1
  local imgs; imgs=$(docker images --format '{{.Repository}}:{{.Tag}}' --filter 'reference=prreview-vylo-chat' 2>/dev/null | grep '^prreview-vylo-chat:' || true)
  # shellcheck disable=SC2086
  [ -z "$imgs" ] || docker rmi $imgs >/dev/null 2>&1
  rm -f "$STATE"; echo "av-chat: removed the chat api, its postgres and images (the voiceLog stack is left to down-all)"
}

case "${1:-}" in
  up) shift; cmd_up "$@";; ask) shift; cmd_ask "$@";; script) shift; cmd_script "$@";;
  usage) cmd_usage;; down) cmd_down;;
  *) die "usage: av-chat.sh up|ask|script|usage|down (see the header)" 2;;
esac
