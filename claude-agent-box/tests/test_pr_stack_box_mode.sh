#!/usr/bin/env bash
# pr-stack.sh and its helpers against stub docker/git/mvn/curl on PATH. Nothing real runs.
#   default mode (PR_STACK_PROJECT unset): argv must stay byte-identical to tests/golden/pr_stack_default_up.txt
#   box mode (PR_STACK_PROJECT=prreview): isolated, capped, key-free stack on the shared box.
# Usage: test_pr_stack_box_mode.sh [bundle dir]       GOLDEN_UPDATE=1 rewrites the golden file.
R=${1:-$(cd "$(dirname "$0")/.." && pwd)}
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
pass=0; fail=0
ok() { if [ "$1" = 0 ]; then pass=$((pass+1)); else fail=$((fail+1)); echo "FAIL $2"; fi; }
SK=$R/usr/local/share/claude-agent/review/skill/voicelog-pr-review/scripts
HARN=$R/usr/local/share/claude-agent/review/harness
GOLDEN=$R/tests/golden/pr_stack_default_up.txt
export STUB_LOG=$T/calls.log STUB_IMAGES=$T/images

mkdir -p "$T/bin"
cat >"$T/bin/docker" <<'S'
#!/usr/bin/env bash
echo "docker $*" >>"$STUB_LOG"
[ "$1" = images ] && [ "${2:-}" = --format ] && { cat "$STUB_IMAGES" 2>/dev/null; true; }
exit 0
S
cat >"$T/bin/git" <<'S'
#!/usr/bin/env bash
echo "git $*" >>"$STUB_LOG"
[ "$1" = -C ] && shift 2
case "$1" in
  rev-parse|merge-base) echo 0123456789abcdef0123456789abcdef01234567 ;;
  log) echo "abc1234 a commit" ;;
  worktree) [ "$2" = add ] && mkdir -p "${@: -2:1}" ;;
esac
exit 0
S
cat >"$T/bin/mvn" <<'S'
#!/usr/bin/env bash
echo "mvn $*" >>"$STUB_LOG"
S
cat >"$T/bin/curl" <<'S'
#!/usr/bin/env bash
echo "curl $*" >>"$STUB_LOG"
printf '200'
S
printf '#!/bin/sh\nexit 0\n' >"$T/bin/sleep"
chmod 755 "$T"/bin/*
export PATH=$T/bin:$PATH

# a stand-in for the Mac harness, with seed scripts that only record
mkdir -p "$T/home" "$T/bhome" "$T/dev/seed/kafka" "$T/dev/seed/mongo" "$T/dev/compose" "$T/vl"
printf 'PG_USER=vylo\n' >"$T/dev/.env"
printf '#!/bin/sh\necho "seed topics"\n' >"$T/dev/seed/kafka/create-topics.sh"
printf '#!/bin/sh\necho "seed provision"\n' >"$T/dev/seed/e2e-provision.sh"
: >"$T/dev/seed/mongo/seed-mongo.js"

norm() { sed -e "s#$T#@T@#g"; }
defrun() {  # default-mode run: log argv and cwd of every external call
  : >"$STUB_LOG"
  ( cd "$T/vl" && env -u PR_STACK_PROJECT VL_REPO="$T/vl" DEV_ENV="$T/dev" PR_REVIEW_WORK="$T/work" HOME="$T/home" MIN_FREE_GB=0 \
      bash "$SK/pr-stack.sh" "$@" >"$T/out.txt" 2>&1 ); echo "rc=$?" >>"$T/out.txt"
}
boxrun() {  # box-mode run in a clean scratch dir; docker calls log their cwd too
  : >"$STUB_LOG"
  ( cd "$T/vl" && PR_STACK_PROJECT=prreview PR_REVIEW_WORK="$T/bhome/work" HOME="$T/bhome" DEV_ENV="$HARN" MIN_FREE_GB=0 \
      bash "$SK/pr-stack.sh" "$@" >"$T/bout.txt" 2>&1 ); echo "rc=$?" >>"$T/bout.txt"
}

echo "== default mode is byte-identical"
cat >"$T/bin/docker" <<'S'
#!/usr/bin/env bash
echo "cwd=$PWD docker $*" >>"$STUB_LOG"
exit 0
S
defrun up 123
norm <"$STUB_LOG" >"$T/default-up.actual"
if [ -n "${GOLDEN_UPDATE:-}" ]; then cp "$T/default-up.actual" "$GOLDEN"; fi
cmp -s "$T/default-up.actual" "$GOLDEN"; ok $? "default_mode_unchanged: argv of 'up 123' equals the golden"
tail -1 "$T/out.txt" | grep -qx 'rc=0'; ok $? "default mode: up exits 0 on the stubs"
cat >"$T/bin/docker" <<'S'
#!/usr/bin/env bash
echo "docker $*" >>"$STUB_LOG"
[ "$1" = images ] && [ "${2:-}" = --format ] && { cat "$STUB_IMAGES" 2>/dev/null; true; }
exit 0
S

sums() { (cd "$HARN" && find . -type f | sort | while read -r f; do cksum "$f"; done); }
BEFORE=$(sums)

echo "== box mode: up-dir"
mkdir -p "$T/src/web"; echo x >"$T/src/pom.xml"
boxrun up-dir "$T/src" t1
tail -1 "$T/bout.txt" | grep -qx 'rc=0'; ok $? "up-dir exits 0 on the stubs"
! grep -qE '^(git|mvn) ' "$STUB_LOG"; ok $? "up_dir_never_calls_git_fetch (no git, no host mvn)"
[ -f "$T/bhome/work/build-t1/pom.xml" ]; ok $? "up-dir builds from a copy at \$WORK/build-<tag>"
grep -qF "docker run --rm --cpus 2 --memory 3g -v $T/bhome/work/build-t1:/src -v prreview-m2:/root/.m2 -w /src maven:3.9-eclipse-temurin-21 mvn -q -B -pl web,admin,heimdall -am -DskipTests package" "$STUB_LOG"; ok $? "maven runs in a capped container with the prreview-m2 volume"
for m in web admin heimdall; do
  grep -qE "^docker build .*--build-arg MODULE=$m .*-t prreview-voicelog-$m:t1 " "$STUB_LOG"; ok $? "image prreview-voicelog-$m:t1"
done
[ "$(grep -c '^docker build ' "$STUB_LOG")" = "$(grep -c '^docker build -q --label claude-review.build=1 ' "$STUB_LOG")" ]; ok $? "every image the review builds carries the claude-review.build label"
C=$(grep '^docker compose' "$STUB_LOG"); n=$(echo "$C" | wc -l | tr -d " ")
[ "$n" -ge 2 ]; ok $? "up-dir makes compose calls ($n)"
[ "$(echo "$C" | grep -c -- '-p prreview ')" = "$n" ]; ok $? "every_compose_call_has_project_prreview"
[ "$(echo "$C" | grep -c -- "--env-file $T/bhome/work/stack.env ")" = "$n" ]; ok $? "every compose call passes --env-file \$WORK/stack.env"
[ "$(echo "$C" | grep -c -- "-f $HARN/")" = "$n" ]; ok $? "every compose call uses the vendored harness path"
echo "$C" | grep -q -- 'up -d.* postgres mongo redis kafka'; ok $? "infra: postgres mongo redis kafka only"
echo "$C" | grep -q -- 'voicelog.dev.yml up -d --no-build'; ok $? "heimdall, web and admin come up from the built images"
grep -q 'docker exec .*prreview-postgres-1 psql' "$STUB_LOG"; ok $? "provisioning goes through prreview-postgres-1"
grep -q 'prreview-mongo-1' "$STUB_LOG"; ok $? "mongo seed goes through prreview-mongo-1"
grep -q 'network prreview-net' "$STUB_LOG"; ok $? "topics are created on prreview-net"
for p in 28082/ums 28080/web 28081/admin; do grep -q "curl .*http://127.0.0.1:$p/actuator/health" "$STUB_LOG"; ok $? "health checked on 127.0.0.1:$p"; done
! grep -E 'mongo.*vylo-dev|vylo-dev-' "$STUB_LOG" | grep -q .; ok $? "no vylo-dev-* container is touched"
grep -q '^CALENDAR_KEY=.\{40,\}' "$T/bhome/work/stack.env"; ok $? "stack.env holds a CALENDAR_KEY"
grep -q '^PR_TAG=t1$' "$T/bhome/work/stack.env"; ok $? "stack.env holds PR_TAG"
grep -q "^PR_FAKE_AWS=$T/bhome/work/fakeaws$" "$T/bhome/work/stack.env"; ok $? "stack.env holds PR_FAKE_AWS"
k1=$(grep '^CALENDAR_KEY=' "$T/bhome/work/stack.env")
! grep -qF "${k1#CALENDAR_KEY=}" "$T/bout.txt" "$STUB_LOG"; ok $? "CALENDAR_KEY is never printed or passed on a command line"
boxrun up-dir "$T/src" t2
k2=$(grep '^CALENDAR_KEY=' "$T/bhome/work/stack.env")
[ "$k1" != "$k2" ]; ok $? "CALENDAR_KEY is fresh per run"
[ "$(sums)" = "$BEFORE" ]; ok $? "up-dir leaves every harness file unchanged (checksums)"

echo "== box mode: unhealthy service"
cat >"$T/bin/curl" <<'S'
#!/usr/bin/env bash
printf '503'
S
boxrun up-dir "$T/src" t3
tail -1 "$T/bout.txt" | grep -qx 'rc=1'; ok $? "a service that never turns healthy fails the run"
grep -q 'Caused by' "$STUB_LOG"; ok $? "the failure reads the service log for 'Caused by'"
! grep -q 'down' "$STUB_LOG"; ok $? "the failed stack is left up for down-all"
cat >"$T/bin/curl" <<'S'
#!/usr/bin/env bash
echo "curl $*" >>"$STUB_LOG"
printf '200'
S

echo "== box mode: baseline-dir"
boxrun baseline-dir "$T/src" b1
tail -1 "$T/bout.txt" | grep -qx 'rc=0'; ok $? "baseline-dir exits 0"
grep -q 'docker run .*-v prreview-m2:/root/.m2.*-pl web -am' "$STUB_LOG"; ok $? "baseline builds web only"
grep -q 'prreview-voicelog-web:b1' "$STUB_LOG" && ! grep -q 'prreview-voicelog-admin:b1' "$STUB_LOG"; ok $? "baseline image is web only"
grep -q -- '--name prreview-baseline-web' "$STUB_LOG" && grep -q -- '-p 127.0.0.1:28090:8080' "$STUB_LOG"; ok $? "baseline runs as prreview-baseline-web on 127.0.0.1:28090"
grep -q 'curl .*http://127.0.0.1:28090/web/actuator/health' "$STUB_LOG"; ok $? "baseline health on 28090"

echo "== box mode: down-all"
mkdir -p "$T/bhome/work/build-x" "$T/bhome/work/build-y"
printf 'prreview-voicelog-web:t1\nprreview-voicelog-admin:t2\nmaven:3.9-eclipse-temurin-21\nvoicelog-web:dev\n' >"$STUB_IMAGES"
boxrun down-all
tail -1 "$T/bout.txt" | grep -qx 'rc=0'; ok $? "down-all exits 0"
D=$(grep '^docker compose' "$STUB_LOG")
[ "$(echo "$D" | grep -c ' down -v')" = 2 ]; ok $? "down_removes_volumes (both files, down -v)"
[ "$(echo "$D" | grep -c -- '-p prreview ')" = "$(echo "$D" | wc -l | tr -d " ")" ]; ok $? "down-all compose calls carry -p prreview"
grep -q 'docker rm -f prreview-baseline-web' "$STUB_LOG"; ok $? "down-all removes the baseline container"
grep -q 'docker image rm.*prreview-voicelog-web:t1' "$STUB_LOG" && grep -q 'docker image rm.*prreview-voicelog-admin:t2' "$STUB_LOG"; ok $? "down-all removes prreview-voicelog images of every tag"
! grep 'image rm' "$STUB_LOG" | grep -qE 'maven|voicelog-web:dev'; ok $? "down-all removes only prreview-voicelog images"
[ ! -e "$T/bhome/work/build-x" ] && [ ! -e "$T/bhome/work/build-y" ] && [ ! -e "$T/bhome/work/stack.env" ]; ok $? "down-all removes build copies and the env file"
! grep -qE 'volume (rm|prune)|prreview-m2' "$STUB_LOG"; ok $? "down-all never touches the prreview-m2 volume"
[ "$(sums)" = "$BEFORE" ]; ok $? "down-all leaves every harness file unchanged (checksums)"
rm -rf "$T/bhome/work"; : >"$STUB_IMAGES"
boxrun down-all
tail -1 "$T/bout.txt" | grep -qx 'rc=0'; ok $? "down-all works with nothing up"

echo "== box mode: clean-up keeps what every review reuses"
printf 'prreview-voicelog-web:t1\nprreview-vylo-chat:pr334\nmongo:7\napache/kafka:3.8.1\npostgres:16-alpine\npython:3.12-slim\nmaven:3.9-eclipse-temurin-21\nvylo-chat:dev\n' >"$STUB_IMAGES"
boxrun down-all
tail -1 "$T/bout.txt" | grep -qx 'rc=0'; ok $? "down-all with chat images exits 0"
grep -qx 'docker image rm -f prreview-vylo-chat:pr334' "$STUB_LOG"; ok $? "down-all removes the review's chat images"
! grep 'image rm' "$STUB_LOG" | grep -qE 'mongo|kafka|postgres|python|maven|vylo-chat:dev'; ok $? "down-all keeps base images and images it did not build"
grep -qx 'docker image prune -f --filter label=claude-review.build=1' "$STUB_LOG"; ok $? "untagged images are pruned only by the review's build label"
! grep -qE 'image prune( .*)? (-a|--all)|system prune|volume prune|builder prune( .*)? (-a|--all)' "$STUB_LOG"; ok $? "never prunes all images, the system, volumes or the whole cache"
grep -qx 'docker builder prune -f --keep-storage 3GB' "$STUB_LOG"; ok $? "the build cache is capped at 3 GB, not cleared"
: >"$STUB_IMAGES"; boxrun down-all --deep
tail -1 "$T/bout.txt" | grep -qx 'rc=0' && grep -qx 'docker builder prune -f --keep-storage 1GB' "$STUB_LOG"; ok $? "down-all --deep caps the build cache at 1 GB"
boxrun down-all --all
tail -1 "$T/bout.txt" | grep -qx 'rc=1' && ! grep -q 'prune' "$STUB_LOG"; ok $? "down-all refuses an unknown option before removing anything"

echo "== box mode: down-all sweep and check (I1), jwt files (M9), status (M3), curl -m (M4), preflight (M11)"
cp "$T/bin/docker" "$T/bin/docker.ok"
cat >"$T/bin/docker" <<'S'
#!/usr/bin/env bash
echo "docker $*" >>"$STUB_LOG"
case "$*" in
  "ps -aq --filter label=com.docker.compose.project=prreview") cat "$STUB_PS" 2>/dev/null; exit "${STUB_PS_RC:-0}";;
  "rm -f c1"|"rm -f c2") [ -n "${STUB_RM_CLEARS:-}" ] && : >"$STUB_PS";;
  "volume ls -q --filter label=com.docker.compose.project=prreview") printf 'prreview_pg_data\nprreview-m2\n';;
  "ps -a --format"*) printf 'prreview-web-1\tx\tUp\nvylo-dev-mongo-1\tx\tUp\ncolleague-api\tx\tUp\n';;
esac
exit 0
S
export STUB_PS=$T/ps
mkdir -p "$T/bhome/work"; : >"$T/bhome/work/jwt-a"; : >"$T/bhome/work/jwt-b"
printf 'c1\nc2\n' >"$STUB_PS"; STUB_RM_CLEARS=1 boxrun down-all
tail -1 "$T/bout.txt" | grep -qx 'rc=0'; ok $? "down-all: leftovers swept by label then gone: exit 0"
grep -q '^docker rm -f c1$' "$STUB_LOG" && grep -q '^docker rm -f c2$' "$STUB_LOG"; ok $? "down-all removes each container found by the prreview label"
grep -q '^docker volume rm -f prreview_pg_data$' "$STUB_LOG"; ok $? "down-all removes a labelled volume"
! grep -q 'volume rm.*prreview-m2' "$STUB_LOG"; ok $? "down-all never removes prreview-m2, even if listed"
grep -q '^docker network rm prreview-net$' "$STUB_LOG"; ok $? "down-all removes the prreview-net network"
[ ! -e "$T/bhome/work/jwt-a" ] && [ ! -e "$T/bhome/work/jwt-b" ]; ok $? "down-all removes the jwt files"
! grep -E '^docker (rm|volume rm|network rm)' "$STUB_LOG" | grep -vE 'prreview|c1|c2' | grep -q .; ok $? "down-all removes only prreview objects"
printf 'c1\n' >"$STUB_PS"; boxrun down-all
tail -1 "$T/bout.txt" | grep -qx 'rc=1' && grep -q 'still there' "$T/bout.txt"; ok $? "down-all exits non-zero when a prreview container survives"
: >"$STUB_PS"; STUB_PS_RC=1 boxrun down-all
tail -1 "$T/bout.txt" | grep -qx 'rc=1'; ok $? "down-all exits non-zero when Docker cannot be queried"
: >"$STUB_PS"; boxrun down-all
tail -1 "$T/bout.txt" | grep -qx 'rc=0'; ok $? "down-all exits 0 when nothing was up"
boxrun status
grep -q prreview-web-1 "$T/bout.txt" && ! grep -qE 'vylo-dev|colleague' "$T/bout.txt"; ok $? "status in box mode lists only prreview containers"
cp "$T/bin/docker.ok" "$T/bin/docker"
boxrun up-dir "$T/src" m4; grep -q 'curl -m 5 -s -o /dev/null .*127.0.0.1:28082' "$STUB_LOG"; ok $? "box mode health probes use curl -m 5"
cat >"$T/bin/docker" <<'S'
#!/usr/bin/env bash
[ "$1" = images ] && [ "${2:-}" != --format ] && exit 1
exit 0
S
boxrun up-dir "$T/src" m11
tail -1 "$T/bout.txt" | grep -qx 'rc=1' && grep -q 'docker group' "$T/bout.txt" && ! grep -qi colima "$T/bout.txt"; ok $? "preflight in box mode points at the docker group, not Colima"
( cd "$T/vl" && env -u PR_STACK_PROJECT VL_REPO="$T/vl" DEV_ENV="$T/dev" PR_REVIEW_WORK="$T/work" HOME="$T/home" bash "$SK/pr-stack.sh" status >"$T/o.txt" 2>&1 ); true
( cd "$T/vl" && env -u PR_STACK_PROJECT VL_REPO="$T/vl" DEV_ENV="$T/dev" PR_REVIEW_WORK="$T/work" HOME="$T/home" MIN_FREE_GB=0 bash "$SK/pr-stack.sh" up 1 >"$T/o.txt" 2>&1 ); grep -q colima "$T/o.txt"; ok $? "preflight in default mode keeps the Colima advice"
cp "$T/bin/docker.ok" "$T/bin/docker"

echo "== box mode: work dir, usage, failing steps"
( cd "$T/vl" && PR_STACK_PROJECT=prreview PR_REVIEW_WORK=/tmp/elsewhere HOME="$T/bhome" DEV_ENV="$HARN" bash "$SK/pr-stack.sh" down-all >"$T/w.txt" 2>&1 ); [ $? != 0 ] && grep -q 'absolute path under' "$T/w.txt"; ok $? "PR_REVIEW_WORK outside \$HOME and /srv/prreview is refused"
( cd "$T/vl" && PR_STACK_PROJECT=prreview HOME="$T/bhome" DEV_ENV="$HARN" bash "$SK/pr-stack.sh" bogus >"$T/u.txt" 2>&1 ); head -1 "$T/u.txt" | grep -q 'Box mode' && grep -q 'down-all' "$T/u.txt" && ! grep -q '^set -e' "$T/u.txt"; ok $? "usage prints the box lines"
cp "$T/bin/docker" "$T/bin/docker.ok"
cat >"$T/bin/docker" <<'S'
#!/usr/bin/env bash
echo "docker $*" >>"$STUB_LOG"
case "$*" in *"up -d postgres"*) echo "port is already allocated"; exit 1;; esac
exit 0
S
boxrun up-dir "$T/src" f1
tail -1 "$T/bout.txt" | grep -qx 'rc=1' && grep -q 'port is already allocated' "$T/bout.txt"; ok $? "a failing infra start shows the tail of infra.log"
cat >"$T/bin/docker" <<'S'
#!/usr/bin/env bash
echo "docker $*" >>"$STUB_LOG"
case "$*" in *pg_isready*) exit 1;; esac
exit 0
S
boxrun up-dir "$T/src" f2
tail -1 "$T/bout.txt" | grep -qx 'rc=1' && grep -q 'infra did not become ready' "$T/bout.txt"; ok $? "infra that never gets ready fails with 'infra did not become ready'"
cp "$T/bin/docker.ok" "$T/bin/docker"

echo "== box mode: JVM caps (vendored compose)"
V=$HARN/compose/voicelog.dev.yml
[ "$(grep -c 'JVM_OPTIONS: "-Xms128m -Xmx768m"' "$V")" = 3 ]; ok $? "jvm_services_get_xmx768m: web, admin and heimdall"
[ "$(grep -c 'mem_limit: 1g' "$V")" = 3 ] && [ "$(grep -c 'cpus: 0.5' "$V")" = 3 ]; ok $? "web, admin, heimdall: 1 GB, 0.5 CPU"
I=$HARN/docker-compose.infra.yml
grep -A8 '^  mongo:' "$I" | grep -q 'mem_limit: 1g'; ok $? "mongo 1g"
grep -A22 '^  kafka:' "$I" | grep -q 'mem_limit: 1g'; ok $? "kafka 1g"
grep -A8 '^  postgres:' "$I" | grep -q 'mem_limit: 256m'; ok $? "postgres 256m"
grep -A8 '^  redis:' "$I" | grep -q 'mem_limit: 256m'; ok $? "redis 256m"
cpus=$(grep -E '^    cpus:' "$I" "$V" | awk '{s+=$NF} END {print s}')
awk -v s="$cpus" 'BEGIN {exit !(s <= 2.4)}'; ok $? "CPU caps total about 2 (got $cpus)"
grep -qE '^\s+ports:' "$I"; [ $? != 0 ]; ok $? "infra publishes no host ports"
grep -q '127.0.0.1:28082' "$V" && grep -q '127.0.0.1:28080' "$V" && grep -q '127.0.0.1:28081' "$V"; ok $? "service ports bind 127.0.0.1 only"
grep -E 'ports:' "$V" | grep -qv '127.0.0.1:'; [ $? != 0 ]; ok $? "no port is published on all interfaces"

echo "== vendored harness holds no secrets"
[ -f "$HARN/env.stub" ] && [ ! -e "$HARN/.env" ]; ok $? "env.stub exists, no .env"
! grep -rnE 'AKIA[0-9A-Z]{12,}|sk-[A-Za-z0-9_-]{20,}|-----BEGIN|xox[bp]-|ghp_[A-Za-z0-9]{20,}' "$HARN" | grep -q .; ok $? "no secret-looking value anywhere in the harness"
bad=$(grep -E '^[A-Z_]*(KEY|TOKEN|SECRET|PASSWORD)[A-Z_]*=' "$HARN/env.stub" | grep -vE '=(stub|vylo|dev-super-admin-token)?$' | grep -vE '=stub[-_a-z0-9]*$')
[ -z "$bad" ]; ok $? "env.stub: key, token and password values are stub or dev values"
! grep -rq 'calendar.token.local.master-key=' "$HARN/config"; ok $? "no calendar.token.local.master-key= line in the config"
grep -q 'calendar.token.local.master-key: \${CALENDAR_KEY' "$V"; ok $? "web gets the calendar key from CALENDAR_KEY"
! grep -rqE 'vylo-dev-|container_name' "$HARN"; ok $? "harness names nothing outside prreview"
for f in docker-compose.infra.yml compose/voicelog.dev.yml config/web-application-dev.properties config/admin-application-dev.properties config/heimdall-application-dev.properties seed/e2e-provision.sh seed/kafka/create-topics.sh seed/mongo/seed-mongo.js seed/postgres/00-create-databases.sql env.stub; do
  [ -f "$HARN/$f" ]; ok $? "harness has $f"
done
for x in Makefile smoke stt.dev.yml audioverse.dev.yml vylo-chat.dev.yml; do [ -z "$(find "$HARN" -name "*$x*")" ]; ok $? "harness leaves out $x"; done

echo "== helpers in box mode"
cat >"$T/bin/docker" <<'S'
#!/usr/bin/env bash
echo "docker $*" >>"$STUB_LOG"
[ "$2" = prreview-redis-1 ] && [ "$4" = GET ] && echo 123456
exit 0
S
: >"$STUB_LOG"
PR_STACK_PROJECT=prreview PATH=$T/bin:$PATH bash "$SK/login.sh" a@b.c "$T/jwt" >/dev/null 2>&1
grep -q 'exec prreview-redis-1 redis-cli' "$STUB_LOG" && ! grep -q vylo-dev "$STUB_LOG"; ok $? "login.sh uses prreview-redis-1 in box mode"
grep -q 'http://127.0.0.1:28082/ums/api/auth/otp/send' "$STUB_LOG"; ok $? "login.sh uses 127.0.0.1:28082 in box mode"
: >"$STUB_LOG"
PATH=$T/bin:$PATH bash "$SK/login.sh" a@b.c "$T/jwt" >/dev/null 2>&1
grep -q 'exec vylo-dev-redis-1 redis-cli' "$STUB_LOG" && grep -q 'http://localhost:18082/ums' "$STUB_LOG"; ok $? "login.sh unchanged in default mode"
: >"$STUB_LOG"; echo tok >"$T/jwt"
PR_STACK_PROJECT=prreview bash "$SK/mongo.sh" 'db.x.find()' >/dev/null 2>&1
grep -q 'exec -i prreview-mongo-1 mongosh' "$STUB_LOG"; ok $? "mongo.sh uses prreview-mongo-1 in box mode"
: >"$STUB_LOG"; bash "$SK/mongo.sh" 'db.x.find()' >/dev/null 2>&1
grep -q 'exec -i vylo-dev-mongo-1 mongosh' "$STUB_LOG"; ok $? "mongo.sh unchanged in default mode"
: >"$STUB_LOG"
PR_STACK_PROJECT=prreview bash "$SK/api.sh" "$T/jwt" GET /api/v1/info >/dev/null 2>&1
grep -q 'curl .*http://127.0.0.1:28080/web/api/v1/info' "$STUB_LOG"; ok $? "api.sh targets 127.0.0.1:28080 in box mode"
: >"$STUB_LOG"; bash "$SK/api.sh" "$T/jwt" GET /api/v1/info >/dev/null 2>&1
grep -q 'curl .*http://localhost:18080/web/api/v1/info' "$STUB_LOG"; ok $? "api.sh unchanged in default mode"
: >"$STUB_LOG"
PR_STACK_PROJECT=prreview bash "$SK/burst.sh" 1 "$T/jwt" GET /api/v1/info >/dev/null 2>&1; wait
grep -q 'http://127.0.0.1:28080/web/api/v1/info' "$STUB_LOG"; ok $? "burst.sh targets 127.0.0.1:28080 in box mode"
: >"$STUB_LOG"
env -u PR_STACK_PROJECT bash "$SK/dep-down.sh" vylo-dev-mongo-1 -- true >/dev/null 2>&1
grep -q 'docker stop vylo-dev-mongo-1' "$STUB_LOG"; ok $? "dep-down.sh passes its container through"

echo "== dep-down.sh guard"
: >"$STUB_LOG"
PR_STACK_PROJECT=prreview bash "$SK/dep-down.sh" vylo-dev-mongo-1 -- true >"$T/dd.txt" 2>&1; rc=$?
[ "$rc" != 0 ] && grep -q 'prreview-' "$T/dd.txt" && ! grep -q 'docker' "$STUB_LOG"; ok $? "dep-down.sh in box mode refuses a non-prreview container and touches nothing"
: >"$STUB_LOG"
PR_STACK_PROJECT=prreview bash "$SK/dep-down.sh" prreview-mongo-1 -- true >/dev/null 2>&1
grep -q 'docker stop prreview-mongo-1' "$STUB_LOG"; ok $? "dep-down.sh in box mode accepts a prreview-* container"

printf '\n%d passed, %d failed\n' "$pass" "$fail"
[ "$fail" = 0 ]
