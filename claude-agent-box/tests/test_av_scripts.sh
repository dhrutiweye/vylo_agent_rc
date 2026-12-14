#!/usr/bin/env bash
# av-test.sh and av-chat.sh against a fake docker/curl on PATH. Nothing real runs.
# Usage: test_av_scripts.sh [bundle dir]
R=${1:-$(cd "$(dirname "$0")/.." && pwd)}
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
pass=0; fail=0
ok() { if [ "$1" = 0 ]; then pass=$((pass+1)); else fail=$((fail+1)); echo "FAIL $2"; fi; }
SK=$R/usr/local/share/claude-agent/review/skill/voicelog-pr-review/scripts
export STUB_LOG=$T/calls.log

mkdir -p "$T/bin"
cat >"$T/bin/docker" <<'S'
#!/usr/bin/env bash
echo "docker $*" >>"$STUB_LOG"
case " $* " in *" -i "*) cat >/dev/null;; esac
# the env-file of a `script` run, copied while it still exists
for a in "$@"; do case "$prev" in --env-file) cp "$a" "$STUB_ENVCOPY" 2>/dev/null; ls -l "$a" >"$STUB_ENVCOPY.mode" 2>/dev/null;; esac; prev=$a; done
[ "$1" = inspect ] && echo "${STUB_ADMIN_IMAGE-prreview-voicelog-admin:master}"
[ "$1" = ps ] && case " $* " in *" --format "*) [ -z "${STUB_PS_IMAGES:-}" ] || printf '%s\n' "$STUB_PS_IMAGES"; exit 0;; esac
[ "$1" = images ] && { printf 'prreview-vylo-chat:t1\nprreview-vylo-chat:t2\n'; }
[ "${STUB_PG_UP:-}" = 1 ] && [ "$1" = ps ] && echo abc
[ "$1" = exec ] && [ "${STUB_NO_PGREADY:-}" = 1 ] && exit 1
exit "${STUB_DOCKER_RC:-0}"
S
cat >"$T/bin/curl" <<'S'
#!/usr/bin/env bash
echo "curl $*" >>"$STUB_LOG"
[ "${STUB_CURL_FAIL:-}" = admin ] && case "$*" in *28081*) exit 22;; esac
printf '200'
S
printf '#!/bin/sh\nexit 0\n' >"$T/bin/sleep"
chmod 755 "$T"/bin/*
export PATH=$T/bin:$PATH
export STUB_ENVCOPY=$T/envcopy

# scripts copied beside fakes for pr-stack.sh and login.sh
mkdir -p "$T/s" "$T/work" "$T/vlm"
cp "$SK/av-test.sh" "$SK/av-chat.sh" "$SK/av-affected.sh" "$T/s/" 2>/dev/null
printf '#!/bin/sh\necho "pr-stack $*" >>"$STUB_LOG"\n' >"$T/s/pr-stack.sh"
printf '#!/bin/sh\necho "login $*" >>"$STUB_LOG"; echo tok >"$2"\n' >"$T/s/login.sh"
chmod 755 "$T"/s/*

# a source tree
mkdir -p "$T/src/apps/vylo_chat/scripts" "$T/src/apps/other" "$T/src/libs/helper"
echo "FROM python:3.10.12-slim AS base" >"$T/src/apps/other/Dockerfile"
echo "FROM node:20" >>"$T/src/apps/other/Dockerfile"
echo "FROM python:3.12-slim" >"$T/src/apps/vylo_chat/Dockerfile"
echo 'x=1' >"$T/src/apps/vylo_chat/scripts/eval.py"
mkdir -p "$T/src/apps/nodocker"
echo p >"$T/probe_a.py"

env_av() { env PR_STACK_PROJECT=prreview PR_REVIEW_WORK="$T/work" AV_LLM_BASE_URL=http://prreview-llm-proxy:4000 \
  AV_LLM_USAGE_LOG="$T/usage.jsonl" VL_MASTER_DIR="$T/vlm" "$@"; }
chat() { : >"$STUB_LOG"; env_av bash "$T/s/av-chat.sh" "$@" >"$T/out.txt" 2>&1; echo $? >"$T/rc"; }
rc() { cat "$T/rc"; }

for f in av-test.sh av-chat.sh av-affected.sh; do bash -n "$SK/$f"; ok $? "bash -n $f"; done

echo "== av-test.sh"
: >"$STUB_LOG"; env_av bash "$T/s/av-test.sh" "$T/src" other "$T/probe_a.py" >"$T/out.txt" 2>&1; r=$?
ok $r "av-test exits with docker's code (0 on the stub)"
grep -q '^docker run .*python:3.10.12-slim' "$STUB_LOG"; ok $? "picks python:3.10.12-slim from the Dockerfile"
grep -q -- '--label com.docker.compose.project=prreview' "$STUB_LOG"; ok $? "av-test container carries the prreview label"
grep -q -- '--memory 2g --cpus 2' "$STUB_LOG"; ok $? "av-test is capped"
grep -q -- '--name prreview-av-test-' "$STUB_LOG"; ok $? "av-test container has the prreview-av-test- name prefix"
grep -q 'poetry==2.1.3' "$STUB_LOG" && grep -qF 'DEV="--with dev"' "$STUB_LOG" && grep -qF 'poetry install -q $DEV' "$STUB_LOG" && grep -q 'pytest -q -p no:cacheprovider -o log_cli=false' "$STUB_LOG" && grep -q -- '-rfE' "$STUB_LOG"; ok $? "av-test runs the proven poetry + pytest commands"
grep -q 'dependency install failed' "$STUB_LOG"; ok $? "av-test names the install failure line"
grep -q 'testcontainers' "$STUB_LOG"; ok $? "av-test notes testcontainers errors are expected"
! grep -q 'docker.sock' "$STUB_LOG"; ok $? "av-test mounts no docker socket"
: >"$STUB_LOG"; env_av bash "$T/s/av-test.sh" "$T/src" nodocker >/dev/null 2>&1
grep -q '^docker run .*python:3.12-slim' "$STUB_LOG"; ok $? "no Dockerfile: falls back to python:3.12-slim"
: >"$STUB_LOG"; env_av bash "$T/s/av-test.sh" "$T/src" other --only tests/a.py tests/b.py >/dev/null 2>&1
grep -q 'tests/a.py' "$STUB_LOG" && grep -q 'tests/b.py' "$STUB_LOG"; ok $? "--only paths reach pytest"
STUB_DOCKER_RC=5 env_av bash "$T/s/av-test.sh" "$T/src" other >/dev/null 2>&1; [ $? = 5 ]; ok $? "av-test exit code is the container's"
: >"$STUB_LOG"; env -u PR_STACK_PROJECT bash "$T/s/av-test.sh" "$T/src" other >"$T/o" 2>&1; [ $? = 2 ] && grep -q 'PR_STACK_PROJECT' "$T/o" && ! grep -q '^docker run' "$STUB_LOG"; ok $? "av-test refuses (2) without PR_STACK_PROJECT=prreview"
: >"$STUB_LOG"; STUB_PS_IMAGES=maven:3.9-eclipse-temurin-21 env_av bash "$T/s/av-test.sh" "$T/src" other >"$T/o" 2>&1; [ $? = 2 ] && grep -q 'Maven' "$T/o" && ! grep -q '^docker run' "$STUB_LOG"; ok $? "av-test refuses while a maven container runs"
grep -q '^docker ps .*--filter volume=prreview-m2' "$STUB_LOG"; ok $? "av-test waits only for the review stack's own Maven build (prreview-m2), not a colleague's"
: >"$STUB_LOG"; STUB_PG_UP=1 env_av bash "$T/s/av-test.sh" "$T/src" other >"$T/o" 2>&1; [ $? = 2 ] && grep -q 'another av-test' "$T/o" && ! grep -q '^docker run' "$STUB_LOG"; ok $? "av-test refuses while another av-test container runs"
grep -q "ps -q --filter name=^prreview-av-test-" "$STUB_LOG"; ok $? "the av-test check is by name prefix"
bash "$T/s/av-test.sh" "$T/src/nope" other >/dev/null 2>&1; [ $? != 0 ]; ok $? "av-test refuses a missing app"

echo "== av-test.sh on a lib, and Python from pyproject"
mkdir -p "$T/src/libs/kafka_lib/tests"; printf '[project]\nrequires-python = "==3.10.12"\n' >"$T/src/libs/kafka_lib/pyproject.toml"
: >"$STUB_LOG"; env_av bash "$T/s/av-test.sh" "$T/src" libs/kafka_lib "$T/probe_a.py" >/dev/null 2>&1; r=$?
ok $r "av-test runs a lib target"
grep -q '^docker run .*python:3.10.12-slim' "$STUB_LOG"; ok $? "a lib without a Dockerfile gets the Python its requires-python names"
grep -q 'cd libs/kafka_lib' "$STUB_LOG"; ok $? "the lib's suite runs in libs/<lib>"
grep -q 'import pytest' "$STUB_LOG" && grep -q 'pip install -q pytest' "$STUB_LOG"; ok $? "pytest is added when the target does not bring it"
grep -q 'tool\\.poetry\\.group\\.dev' "$STUB_LOG"; ok $? "--with dev only when the dev group exists"
mkdir -p "$T/src/apps/nodocker"; printf 'requires-python = ">=3.11,<3.13"\n' >"$T/src/apps/nodocker/pyproject.toml"
: >"$STUB_LOG"; env_av bash "$T/s/av-test.sh" "$T/src" apps/nodocker >/dev/null 2>&1
grep -q '^docker run .*python:3.11-slim' "$STUB_LOG"; ok $? "an app without a Dockerfile uses its requires-python lower bound; apps/<app> is accepted"
rm "$T/src/apps/nodocker/pyproject.toml"
for bad in libs/../x libs/a/b 'apps/x;y'; do env_av bash "$T/s/av-test.sh" "$T/src" "$bad" >/dev/null 2>&1; [ $? = 2 ]; ok $? "av-test refuses the target $bad"; done

echo "== av-affected.sh"
A=$T/aff; mkdir -p "$A/apps/chat" "$A/apps/flow" "$A/apps/sched" "$A/libs/helper" "$A/libs/models/tests" "$A/libs/hist/tests" "$A/libs/pg"
: >"$A/libs/models/tests/test_m.py"; : >"$A/libs/hist/tests/test_h.py"
printf 'dependencies = ["helper @ ../helper"]\n' >"$A/libs/models/pyproject.toml"
printf 'dependencies = [\n "helper @ ../helper",\n]\n' >"$A/libs/hist/pyproject.toml"
printf '"models @ ../../libs/models",\n# "pg @ ../../libs/pg",\n' >"$A/apps/chat/pyproject.toml"
printf '"hist @ ../../libs/hist",\n"pg @ ../../libs/pg",\n' >"$A/apps/flow/pyproject.toml"
printf '"x @ ../../libs/other",\n' >"$A/apps/sched/pyproject.toml"
aff() { bash "$T/s/av-affected.sh" "$A" "$@" 2>/dev/null | tr '\n' ' '; }
[ "$(aff libs/helper/src/a.py)" = "libs/hist libs/models chat flow " ]; ok $? "a lib with no tests: the libs and apps that use it, through other libs too"
[ "$(aff libs/pg/a.py)" = "flow " ]; ok $? "a commented dependency does not count"
[ "$(aff apps/sched/x.py libs/models/y.py)" = "libs/models sched chat " ]; ok $? "what the PR changed comes first, then what uses it"
[ "$(aff README.md .github/w.yml apps/gone/x.py)" = "" ]; ok $? "no app or lib changed: nothing to run"
printf '{"files":[{"path":"libs/pg/q.py"},{"path":"docs/a.md"}]}' >"$T/pr.json"
[ "$(aff "$T/pr.json")" = "flow " ]; ok $? "reads the changed files from pr.json"
bash "$T/s/av-affected.sh" "$A" libs/helper/a.py 2>&1 >/dev/null | grep -q 'libs/helper: changed, no tests'; ok $? "says why each suite is listed (stderr)"
bash "$T/s/av-affected.sh" "$A" >/dev/null 2>&1; [ $? = 2 ]; ok $? "av-affected with no paths exits 2"

echo "== av-chat.sh refusals"
env -u PR_STACK_PROJECT AV_LLM_BASE_URL=x bash "$T/s/av-chat.sh" down >"$T/o" 2>&1; [ $? = 2 ]; ok $? "no PR_STACK_PROJECT exits 2"
env PR_STACK_PROJECT=prreview PR_REVIEW_WORK="$T/work" bash "$T/s/av-chat.sh" down >"$T/o" 2>&1; [ $? = 2 ]; ok $? "missing AV_LLM_BASE_URL exits 2"
grep -q 'AV_LLM_BASE_URL' "$T/o"; ok $? "the refusal says why"
for k in ANTHROPIC_API_KEY LITELLM_BASE_URL DATABASE_URL RUN_MAX_COST_USD OPENAI_BASE_URL HTTPS_PROXY ASK_QUESTIONS_PER_HOUR; do
  chat up "$T/src" t1 "$k=evil"; [ "$(rc)" != 0 ] && ! grep -q 'docker' "$STUB_LOG"; ok $? "up refuses $k=... and starts nothing"
done
chat up "$T/src" t1 "bad-key=1"; [ "$(rc)" != 0 ]; ok $? "up refuses a malformed key"

echo "== av-chat.sh up"
STUB_CURL_FAIL=admin chat up "$T/src" t1 ASK_TESTING_CHIPS=false ASK_FOO_BAR=1
ok "$(rc)" "up exits 0 on the stubs"
grep -q "pr-stack up-dir $T/vlm master" "$STUB_LOG"; ok $? "master stack not healthy: up-dir from VL_MASTER_DIR"
grep -q 'pr-stack down-all' "$STUB_LOG"; ok $? "an unhealthy stack is taken down before master is built"
grep -q 'login pr' "$STUB_LOG" && grep -q "$T/work/chat-jwt" "$STUB_LOG"; ok $? "login to \$PR_REVIEW_WORK/chat-jwt"
grep -q "^docker build -q --label claude-review.build=1 -f $T/src/apps/vylo_chat/Dockerfile -t prreview-vylo-chat:t1 $T/src\$" "$STUB_LOG"; ok $? "builds with an absolute -f and context"
mkdir -p "$T/elsewhere"; ( cd "$T/elsewhere" && : >"$STUB_LOG"; env_av bash "$T/s/av-chat.sh" up ../src t3 >/dev/null 2>&1 ); grep -q "^docker build -q --label claude-review.build=1 -f $T/src/apps/vylo_chat/Dockerfile .* $T/src\$" "$STUB_LOG"; ok $? "a relative src from another cwd still builds with absolute paths"
STUB_CURL_FAIL=admin chat up "$T/src" t1 ASK_TESTING_CHIPS=false ASK_FOO_BAR=1
grep -q 'postgres:16-alpine' "$STUB_LOG" && grep -q 'network-alias vylo-chat-postgres' "$STUB_LOG" && grep -q 'prreview-vylo-chat-postgres' "$STUB_LOG"; ok $? "chat postgres started with its alias"
grep -q 'MIGRATE_RUN_ALEMBIC=true .*python -m vylo_chat.store.migrate' "$STUB_LOG"; ok $? "migrate runs once"
grep "python -m vylo_chat.store.migrate" "$STUB_LOG" | grep -q "ANTHROPIC_BASE_URL=http://prreview-llm-proxy:4000"; ok $? "migrate gets the model env (load_config needs a provider to boot)"
A=$(grep '^docker run -d .*prreview-vylo-chat-api' "$STUB_LOG")
echo "$A" | grep -q -- '-p 127.0.0.1:28058:8080' && echo "$A" | grep -q -- '--memory 1g'; ok $? "api published on 127.0.0.1:28058, 1g"
for e in 'DATABASE_URL=postgresql://vylo:vylo@vylo-chat-postgres:5432/vylo_chat' 'REDIS_URL=redis://prreview-redis-1:6379/5' 'VYLO_ADMIN=http://prreview-admin-1:8080/admin' 'VYLO_AUTH_MODE=introspect' 'VYLO_CHAT_RESPONDER=agent' 'WORKER_IN_PROCESS=true' 'ASK_TENANTS=' 'ASK_TESTING_CHIPS=true' 'ASK_QUESTIONS_PER_HOUR=200' 'DAILY_COST_CAP_USD=5' 'RUN_MAX_COST_USD=0.75' 'ANTHROPIC_API_KEY=via-review-proxy' 'ANTHROPIC_BASE_URL=http://prreview-llm-proxy:4000' 'LITELLM_BASE_URL=http://prreview-llm-proxy:4000' 'LITELLM_API_KEY=via-review-proxy' 'VYLO_CHAT_DEFAULT_MODEL=sonnet' 'LANGSMITH_TRACING=false'; do
  echo "$A" | grep -qF -- "-e $e"; ok $? "api env $e"
done
echo "$A" | grep -qF -- '-e ASK_TESTING_CHIPS=false' && echo "$A" | grep -qF -- '-e ASK_FOO_BAR=1'; ok $? "KEY=VAL arguments are passed after the defaults"
echo "$A" | grep -q -- '--network prreview-net'; ok $? "api on prreview-net"
! grep -q 'docker.sock' "$STUB_LOG"; ok $? "no docker socket anywhere"
bad=$(grep '^docker run' "$STUB_LOG" | grep -vc -- '--label com.docker.compose.project=prreview'); [ "$bad" = 0 ]; ok $? "every docker run carries the prreview label"
grep -q 'tag=t1' "$T/work/av-chat.state" && grep -q "src=$T/src" "$T/work/av-chat.state"; ok $? "state file holds tag and src"

echo "== av-chat.sh up, master healthy"
chat up "$T/src" t2
! grep -q 'pr-stack' "$STUB_LOG"; ok $? "healthy master stack is reused (no up-dir)"
grep -q 'docker rm -f prreview-vylo-chat-api' "$STUB_LOG"; ok $? "re-run replaces the api container"
STUB_ADMIN_IMAGE=prreview-voicelog-admin:pr749 chat up "$T/src" t2
grep -q 'pr-stack down-all' "$STUB_LOG" && grep -q "pr-stack up-dir $T/vlm master" "$STUB_LOG"; ok $? "a healthy stack that is not the master build is replaced"
STUB_ADMIN_IMAGE= chat up "$T/src" t2
grep -q "pr-stack up-dir $T/vlm master" "$STUB_LOG"; ok $? "no admin container: master is built"
STUB_PG_UP=1 chat up "$T/src" t2
! grep -q 'postgres:16-alpine' "$STUB_LOG"; ok $? "a running chat postgres is reused"

echo "== av-chat.sh script"
rm -f "$STUB_ENVCOPY" "$STUB_ENVCOPY.mode"
chat up "$T/src" t1 >/dev/null; : >"$STUB_LOG"
chat script scripts/eval.py --limit 3
ok "$(rc)" "script exits 0"
S1=$(grep -- '--network container:prreview-vylo-chat-api' "$STUB_LOG")
! echo "$S1" | grep -q -- "-v $T/src" && echo "$S1" | grep -q -- '^docker run -i ' && echo "$S1" | grep -q -- 'prreview-vylo-chat:t1' && echo "$S1" | grep -q -- 'tar -xf - -C /tmp/eval'; ok $? "script streams the app into the built image on stdin (no bind mount: the image user cannot read the run folder)"
echo "$S1" | grep -q -- '--label com.docker.compose.project=prreview'; ok $? "script container labelled"
echo "$S1" | grep -q -- 'scripts/eval.py --base-url http://localhost:8080 --db-url postgresql://vylo:vylo@vylo-chat-postgres:5432/vylo_chat' && echo "$S1" | grep -q -- '--limit 3'; ok $? "script gets base-url, db-url and the reviewer's args"
grep -q '^VYLO_EVAL_TOKEN=' "$STUB_ENVCOPY" && grep -q '^DATABASE_URL=postgresql://vylo:vylo@vylo-chat-postgres:5432/vylo_chat' "$STUB_ENVCOPY"; ok $? "env-file holds token and DATABASE_URL"
grep -q -- '^-rw-------' "$STUB_ENVCOPY.mode"; ok $? "env-file is mode 600"
f=$(echo "$S1" | sed -E 's/.*--env-file ([^ ]+).*/\1/'); [ ! -e "$f" ]; ok $? "env-file deleted afterwards"
echo "$S1" | grep -q -- '--memory 1g --pids-limit 512'; ok $? "script container has memory and pids limits"
! echo "$S1" | grep -q 'sh -c .*\$'"'"'' ; ok $? "no quoting tricks"
STUB_DOCKER_RC=7 env_av bash "$T/s/av-chat.sh" script scripts/eval.py >/dev/null 2>&1; [ -z "$(ls "$T/work"/av-env.* 2>/dev/null)" ]; ok $? "env-file removed when the run fails"
grep -q 'trap .*rm -f .*EXIT.*INT.*TERM' "$SK/av-chat.sh"; ok $? "env-file removal is trapped (EXIT INT TERM)"
out=$(env_av bash "$T/s/av-chat.sh" script scripts/eval.py 2>&1); ! echo "$out" | grep -q "unbound variable"; ok $? "the EXIT trap does not trip set -u after script returns"
grep -q 'umask 077; "$HERE/login.sh"' "$SK/av-chat.sh"; ok $? "the chat login token is written private (umask 077)"
bash "$T/s/av-test.sh" onlyone >/dev/null 2>&1; [ $? = 2 ]; ok $? "av-test with one argument exits 2"
printf '{"requested":"claude-sonnet-4-6","upstream":"bedrock-global-anthropic-claude-sonnet-4-6","input_tokens":1000000,"output_tokens":1000000,"ms":10}\n{"requested":"gpt-x","upstream":"gpt-x","input_tokens":5,"output_tokens":5,"ms":1}\n' >"$T/usage.jsonl"
env_av bash "$T/s/av-chat.sh" usage >"$T/u.txt" 2>&1; grep -q '\$18.0000' "$T/u.txt" && grep -q 'no rate' "$T/u.txt" && grep -q 'estimated total: \$18.0000' "$T/u.txt"; ok $? "usage prints per-model and total estimated cost, 'no rate' for unknown"
! grep -q 'tok' <<<"$S1"; ok $? "token not in argv"

printf '{"requested":"a","upstream":"a","status":200}\n{"requested":"a","status":429,"refused":"request ceiling reached"}\n{"requested":"a","status":502,"upstream_error":"URLError"}\n{"requested":"a","status":200,"client_disconnected":true}\n' >"$T/usage.jsonl"
env_av bash "$T/s/av-chat.sh" usage >"$T/u.txt" 2>&1
grep -q '429 x1' "$T/u.txt" && grep -q '502 x1' "$T/u.txt" && grep -q 'refused x1' "$T/u.txt" && grep -q 'upstream_error x1' "$T/u.txt" && grep -q 'client_disconnected x1' "$T/u.txt" && grep -q 'harness limits' "$T/u.txt"; ok $? "usage counts non-200 rows by status and refused/upstream_error/client_disconnected, with a note"
echo "== av-chat.sh ask"
chat ask --thread >/dev/null; [ "$(rc)" = 2 ]; ok $? "ask --thread without an id exits 2"
chat ask --thread 'bad id!' q; [ "$(rc)" = 2 ]; ok $? "ask refuses an odd thread id"
chat ask --thread; [ "$(rc)" = 2 ]; ok $? "ask --thread with nothing else exits 2"
grep -q 'AV_THREAD' "$SK/av-chat.sh" && grep -q 'thread_id=%s' "$SK/av-chat.sh"; ok $? "ask passes --thread through and prints thread_id="

echo "== av-chat.sh down"
chat down
ok "$(rc)" "down exits 0"
grep -q 'docker rm -fv prreview-vylo-chat-api prreview-vylo-chat-postgres' "$STUB_LOG"; ok $? "down removes the api and chat postgres"
grep -q 'docker rmi .*prreview-vylo-chat:t1' "$STUB_LOG"; ok $? "down removes prreview-vylo-chat images"
! grep -E '^docker (rm|rmi|stop|kill|volume|compose)' "$STUB_LOG" | grep -vE 'prreview-vylo-chat' | grep -q .; ok $? "down touches nothing else"
! grep -q 'prreview-admin\|prreview-redis\|pr-stack' "$STUB_LOG"; ok $? "down leaves the voiceLog stack alone"

echo "== install and docs"
for f in av-test.sh av-chat.sh av-affected.sh; do grep -qxF "put 755 usr/local/share/claude-agent/review/skill/voicelog-pr-review/scripts/$f" "$R/install-box.sh"; ok $? "install-box.sh installs $f"; done
grep -q 'AudioVerse PRs' "$R/usr/local/share/claude-agent/review/UNATTENDED.md"; ok $? "UNATTENDED.md has the AudioVerse section"
grep -q 'tests only: no live run for' "$R/usr/local/share/claude-agent/review/UNATTENDED.md"; ok $? "not_run_reason vocabulary extended"
grep -q 'AudioVerse runs' "$R/usr/local/share/claude-agent/review/README.md"; ok $? "README has the AudioVerse section"

printf '\n%d passed, %d failed\n' "$pass" "$fail"
[ "$fail" = 0 ]
