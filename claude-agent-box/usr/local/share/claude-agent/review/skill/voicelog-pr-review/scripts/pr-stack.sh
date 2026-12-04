#!/usr/bin/env bash
# pr-stack.sh — run a voiceLog PR on the local vylo-dev-env stack (individual tenant, TE000).
#
#   pr-stack.sh up <PR> [--full]     build the PR head and start infra + web/admin/heimdall.
#                                    --full also starts stt (light) and AudioVerse (origin/master)
#                                    for the upload -> transcript -> summary flow.
#   pr-stack.sh baseline <PR>        build web from the PR's merge-base and run it on :18090
#                                    (container prreview-baseline-web) for before/after probes.
#   pr-stack.sh status               containers, health, free disk.
#   pr-stack.sh down <PR> [--keep-images]
#                                    stop everything (volumes kept), remove the worktrees and images.
#   pr-stack.sh drafts               print (and create) this week's drafts folder.
#
# Nothing in the app repos or in vylo-dev-env is edited. The PR is built in a detached worktree
# under $PR_REVIEW_WORK, and its images are tagged :pr<N>, never :dev, so a later plain `make up`
# cannot run PR code by accident.
#
# Box mode (PR_STACK_PROJECT=prreview, the shared review box): an isolated, capped stack from a
# prepared source tree. No git, no host Java, no credentials; Maven runs in a container.
#   pr-stack.sh up-dir <dir> <tag>        copy <dir>, build web/admin/heimdall, start the stack
#   pr-stack.sh baseline-dir <dir> <tag>  build web from <dir>, run it on 127.0.0.1:28090
#   pr-stack.sh down-all [--deep]         remove the stack, its volumes, images, build copies; cap the build cache
#   pr-stack.sh status | drafts
# Ports: web 28080/web, admin 28081/admin, heimdall 28082/ums, baseline 28090/web (127.0.0.1 only).
set -euo pipefail

BOX=0; [ "${PR_STACK_PROJECT:-}" = prreview ] && BOX=1

VL_REPO="${VL_REPO:-$HOME/Documents/code/vylo/voiceLog}"
AV_REPO="${AV_REPO:-$HOME/Documents/code/python/AudioVerse}"
if [ "$BOX" = 1 ]; then
  DEV_ENV="${DEV_ENV:-/usr/local/share/claude-agent/review/harness}"   # read-only: nothing is written there
  WORK="${PR_REVIEW_WORK:-$HOME/.cache/prreview}"
  case "$WORK" in
    "$HOME"/*|/srv/prreview/*) case "$WORK" in *..*) echo "pr-stack: PR_REVIEW_WORK must not contain '..'" >&2; exit 1;; esac;;
    *) echo "pr-stack: PR_REVIEW_WORK must be an absolute path under \$HOME or /srv/prreview (got '$WORK')" >&2; exit 1;;
  esac
else
  DEV_ENV="${DEV_ENV:-$HOME/Documents/code/server/vylo-dev-env}"
  WORK="${PR_REVIEW_WORK:-$HOME/.cache/vylo-pr-review}"
fi
DRAFTS="${DRAFTS:-$HOME/Documents/code/vylo/drafts}"
MIN_FREE_GB="${MIN_FREE_GB:-10}"
MODULES=(web admin heimdall)

die()  { echo "pr-stack: $*" >&2; exit 1; }
say()  { echo "[pr-stack] $*"; }
free_gb() { df -k "$HOME" | awk 'NR==2 {printf "%d", $4/1024/1024}'; }
# stdin closed on purpose: `docker compose run` otherwise eats the rest of a heredoc script.
dc()   { (cd "$DEV_ENV" && docker compose --env-file .env "$@" </dev/null); }

preflight() {
  if [ "$BOX" = 1 ]; then
    docker images >/dev/null 2>&1 || die "Docker is not reachable: is the review user in the docker group (REVIEW_STACK=1, then add-review-user.sh)?"
  else
    docker images >/dev/null 2>&1 || die "Docker is not healthy. If it reports input/output errors, free disk space, then: colima stop && colima start"
  fi
  local g; g=$(free_gb)
  [ "$g" -ge "$MIN_FREE_GB" ] || die "only ${g} GB free on this Mac; builds need ~${MIN_FREE_GB} GB. A full disk corrupts the Colima VM. Free space first (docker builder prune -af; colima ssh -- sudo fstrim -av)."
  if [ "$BOX" = 1 ]; then [ -f "$DEV_ENV/env.stub" ] || die "$DEV_ENV/env.stub is missing"
  else [ -f "$DEV_ENV/.env" ] || die "$DEV_ENV/.env is missing"; fi
}

worktree_at() {  # <repo> <dir> <commit>
  local repo="$1" dir="$2" commit="$3"
  if [ -d "$dir/.git" ] || [ -f "$dir/.git" ]; then git -C "$dir" checkout -q --detach "$commit"
  else mkdir -p "$(dirname "$dir")"; git -C "$repo" worktree add -q --detach "$dir" "$commit"; fi
}

build_voicelog() {  # <dir> <tag> <module...>
  local dir="$1" tag="$2"; shift 2
  local list; list=$(IFS=,; echo "$*")
  say "maven package ($list) in $dir"
  # Plain mvn with -am: ./mvnw trips a Lombok/JDK mismatch in commerce, and without -am the build
  # compiles against whatever stale core jar another worktree left in ~/.m2.
  (cd "$dir" && mvn -q -pl "$list" -am -DskipTests package) || die "maven build failed in $dir"
  local m; for m in "$@"; do
    docker build -q --build-arg MODULE="$m" -t "voicelog-$m:$tag" "$dir" >/dev/null 2>"$WORK/docker-build.log" \
      || { cat "$WORK/docker-build.log" >&2; die "docker build failed for $m"; }
    say "image voicelog-$m:$tag"
  done
}

wait_http() {  # <url> <tries>
  local i c m=(); [ "$BOX" = 1 ] && m=(-m 5)   # box mode: a half-open connection must not hang a probe
  for i in $(seq 1 "${2:-60}"); do c=$(curl ${m[@]+"${m[@]}"} -s -o /dev/null -w '%{http_code}' "$1" || true); [ "$c" = 200 ] && return 0; sleep 3; done; return 1
}

cmd_up() {
  local pr="${1:-}"; [ -n "$pr" ] || die "usage: pr-stack.sh up <PR> [--full]"; local full="${2:-}"
  preflight
  git -C "$VL_REPO" fetch -q origin "pull/$pr/head" master
  local sha; sha=$(git -C "$VL_REPO" rev-parse FETCH_HEAD)
  local dir="$WORK/voiceLog-pr$pr"
  worktree_at "$VL_REPO" "$dir" "$sha"
  say "PR #$pr head $(git -C "$dir" log -1 --format='%h %s' | cut -c1-90)"
  build_voicelog "$dir" "pr$pr" "${MODULES[@]}"
  local ov="$WORK/pr$pr.images.yml"
  printf 'services:\n  web:      {image: "voicelog-web:pr%s"}\n  heimdall: {image: "voicelog-heimdall:pr%s"}\n  admin:    {image: "voicelog-admin:pr%s"}\n' "$pr" "$pr" "$pr" > "$ov"

  say "infra"
  dc -f docker-compose.infra.yml up -d >/dev/null 2>&1
  local i; for i in $(seq 1 60); do
    docker exec vylo-dev-mongo-1 mongosh --quiet --eval 1 >/dev/null 2>&1 && docker exec vylo-dev-postgres-1 pg_isready -q 2>/dev/null && break; sleep 2
  done
  (cd "$DEV_ENV" && bash seed/kafka/create-topics.sh </dev/null >/dev/null 2>&1) || say "WARN: topic creation reported an error"
  docker cp "$DEV_ENV/seed/mongo/seed-mongo.js" vylo-dev-mongo-1:/tmp/seed-mongo.js
  docker exec vylo-dev-mongo-1 mongosh --quiet /tmp/seed-mongo.js </dev/null >/dev/null
  (cd "$DEV_ENV" && bash seed/e2e-provision.sh </dev/null >/dev/null 2>&1) || die "seed/e2e-provision.sh failed"

  say "voiceLog services on the PR build"
  dc -f compose/voicelog.dev.yml -f "$ov" up -d --no-build --force-recreate >/dev/null 2>&1

  if [ "$full" = "--full" ]; then
    say "stt (light) + AudioVerse (origin/master)"
    docker image inspect stt-core-api-light:dev stt-core-stt:dev stt-core-speaker-tagging-light:dev stt-core-migrate:dev >/dev/null 2>&1 \
      || dc -f compose/stt.dev.yml build api stt-worker speaker-tagging migrate >/dev/null 2>&1 || die "stt image build failed"
    dc -f compose/stt.dev.yml run --rm -T migrate >/dev/null 2>&1 || die "stt migrations failed (is stt-platform behind origin/master?)"
    # A laptop cannot receive ElevenLabs webhooks; with them on, a job waits for one forever.
    (export ELEVENLABS_USE_WEBHOOKS=false; dc -f compose/stt.dev.yml up -d --no-build api stt-worker speaker-tagging >/dev/null 2>&1)
    git -C "$AV_REPO" fetch -q origin master
    worktree_at "$AV_REPO" "$WORK/AudioVerse-master" "$(git -C "$AV_REPO" rev-parse origin/master)"
    (export AUDIOVERSE_CONTEXT="$WORK/AudioVerse-master"
     docker image inspect audioverse-ai-work-flow:dev >/dev/null 2>&1 || dc -f compose/audioverse.dev.yml build ai-work-flow >/dev/null 2>&1 || die "AudioVerse image build failed"
     dc -f compose/audioverse.dev.yml up -d --no-build ai-work-flow >/dev/null 2>&1)
    wait_http http://localhost:8000/health 40 || say "WARN: stt api is not healthy (docker logs stt-dev-api-1)"
  fi

  local ok=1 s
  for s in "web:18080/web" "admin:18081/admin" "heimdall:18082/ums"; do
    if wait_http "http://localhost:${s#*:}/actuator/health" 60; then say "${s%%:*} healthy"; else say "FAIL: ${s%%:*} did not start"; ok=0; fi
  done
  [ "$ok" = 1 ] || die "a service failed to boot. Its log is inside the container: docker exec voicelog-dev-<svc>-1 sh -c 'ls -t /data/*/*server.log | head -1' (grep 'Caused by')"
  say "ready. web http://localhost:18080/web  admin :18081/admin  heimdall :18082/ums  (free: $(free_gb) GB)"
}

cmd_baseline() {
  local pr="${1:-}"; [ -n "$pr" ] || die "usage: pr-stack.sh baseline <PR>"
  preflight
  local head="$WORK/voiceLog-pr$pr"; [ -d "$head" ] || die "run 'up $pr' first"
  local base; base=$(git -C "$VL_REPO" merge-base origin/master "$(git -C "$head" rev-parse HEAD)")
  local dir="$WORK/voiceLog-base$pr"
  worktree_at "$VL_REPO" "$dir" "$base"
  say "baseline = merge-base $(git -C "$dir" log -1 --format='%h %s' | cut -c1-90)"
  build_voicelog "$dir" "base$pr" web
  local ov="$WORK/base$pr.images.yml"
  printf 'services:\n  web: {image: "voicelog-web:base%s"}\n' "$pr" > "$ov"
  docker rm -f prreview-baseline-web >/dev/null 2>&1 || true
  dc -f compose/voicelog.dev.yml -f "$ov" run -d --no-deps --name prreview-baseline-web -p 18090:8080 web >/dev/null 2>&1
  wait_http http://localhost:18090/web/actuator/health 60 || die "baseline web did not start"
  say "baseline web ready on http://localhost:18090/web (same databases as the PR build)"
}

cmd_status() {
  local pat='vylo-dev|voicelog|stt-dev|audioverse|prreview'; [ "$BOX" = 1 ] && pat='prreview'   # box mode: never list a colleague's containers
  docker ps -a --format '{{.Names}}\t{{.Image}}\t{{.Status}}' | grep -E "$pat" || echo "(no stack containers)"
  echo "free disk: $(free_gb) GB"
}

cmd_down() {
  local pr="${1:-}"; [ -n "$pr" ] || die "usage: pr-stack.sh down <PR> [--keep-images]"; local keep="${2:-}"
  docker rm -f prreview-baseline-web >/dev/null 2>&1 || true
  local f; for f in compose/audioverse.dev.yml compose/stt.dev.yml compose/voicelog.dev.yml docker-compose.infra.yml; do
    # No -v anywhere: the data volumes hold the seeded tenant and must survive.
    (export AUDIOVERSE_CONTEXT="${AUDIOVERSE_CONTEXT:-$AV_REPO}"; dc -f "$f" down >/dev/null 2>&1) || true
  done
  local d; for d in "$WORK/voiceLog-pr$pr" "$WORK/voiceLog-base$pr"; do
    [ -d "$d" ] && git -C "$VL_REPO" worktree remove --force "$d" 2>/dev/null || true
  done
  rm -f "$WORK/pr$pr.images.yml" "$WORK/base$pr.images.yml"
  if [ "$keep" != "--keep-images" ]; then
    local m; for m in "${MODULES[@]}"; do docker image rm "voicelog-$m:pr$pr" "voicelog-$m:base$pr" >/dev/null 2>&1 || true; done
  fi
  say "stack down, volumes kept. free: $(free_gb) GB"
}

cmd_drafts() {
  local d; d="$DRAFTS/$(python3 -c "import datetime as d; t=d.date.today(); print('week-'+str(t-d.timedelta(days=t.weekday())))")"
  mkdir -p "$d"; echo "$d"
}

# ---------------------------------------------------------------------------------------------
# Box mode
# ---------------------------------------------------------------------------------------------
MAVEN_IMAGE=maven:3.9-eclipse-temurin-21
BUILD_LABEL=claude-review.build=1   # on every image the review builds, so clean-up never touches anyone else's
CACHE_KEEP_GB="${PR_STACK_CACHE_KEEP_GB:-3}"          # build cache kept after each review, least recently used goes first
CACHE_KEEP_DEEP_GB="${PR_STACK_CACHE_KEEP_DEEP_GB:-1}" # down-all --deep: the runner asks for it when disk is low
box_dc() { docker compose -p prreview --env-file "$WORK/stack.env" "$@" </dev/null; }
box_infra()    { echo "$DEV_ENV/docker-compose.infra.yml"; }
box_voicelog() { echo "$DEV_ENV/compose/voicelog.dev.yml"; }

box_check_tag() { case "${1:-}" in ''|*[!A-Za-z0-9_.-]*) die "tag must be letters, digits, . _ - (got '${1:-}')";; esac; }

box_env() {  # <tag> [fresh]: stack.env = env.stub + a CALENDAR_KEY made now + this run's tag and AWS dir
  mkdir -p "$WORK/fakeaws"; : >"$WORK/fakeaws/credentials"; : >"$WORK/fakeaws/config"
  [ -f "$DEV_ENV/env.stub" ] || die "$DEV_ENV/env.stub is missing"
  if [ "${2:-}" = fresh ] || [ ! -f "$WORK/stack.env" ]; then
    ( umask 077
      { cat "$DEV_ENV/env.stub"; printf '\nCALENDAR_KEY=%s\nPR_TAG=%s\nPR_FAKE_AWS=%s\n' \
          "$(head -c 32 /dev/urandom | base64)" "$1" "$WORK/fakeaws"; } >"$WORK/stack.env" )
  fi
}

box_rm_builds() {  # <path...>: remove build copies; Maven ran as root, so fall back to removing them in a container
  rm -rf "$@" 2>/dev/null || true
  local p left=0; for p in "$@"; do [ -e "$p" ] && left=1; done
  [ "$left" = 0 ] && return 0
  docker run --rm -v "$WORK:/w" --entrypoint sh "$MAVEN_IMAGE" -c 'rm -rf /w/build-*' >/dev/null 2>&1 || true
  for p in "$@"; do [ -e "$p" ] && die "cannot remove $p (root-owned build files); remove it as root"; done
  return 0
}

box_build() {  # <dir> <tag> <module...>: copy the tree, build in a container, build the images
  local src="$1" tag="$2"; shift 2
  [ -d "$src" ] || die "no such directory: $src"
  local dir="$WORK/build-$tag" list; list=$(IFS=,; echo "$*")
  box_rm_builds "$dir"; cp -a "$src" "$dir"   # the source may be read-only and Maven writes target/
  say "maven package ($list) in a container"
  docker run --rm --cpus 2 --memory 3g -v "$dir:/src" -v prreview-m2:/root/.m2 -w /src "$MAVEN_IMAGE" \
    mvn -q -B -pl "$list" -am -DskipTests package </dev/null || die "maven build failed"
  local m; for m in "$@"; do
    docker build -q --label "$BUILD_LABEL" --build-arg MODULE="$m" -t "prreview-voicelog-$m:$tag" "$dir" >/dev/null 2>"$WORK/docker-build.log" \
      || { cat "$WORK/docker-build.log" >&2; die "docker build failed for $m"; }
    say "image prreview-voicelog-$m:$tag"
  done
}

box_why() {  # <service> <container>: the Caused by lines of the newest server log
  echo "--- $1: Caused by" >&2
  docker exec "$2" sh -c 'f=$(ls -t /data/*/*server.log 2>/dev/null | head -1); [ -n "$f" ] && grep "Caused by" "$f" | tail -n 20' </dev/null >&2 || true
}

box_fail() {  # <step> <message>: show the last 30 lines of that step's log, then stop
  [ -f "$WORK/$1.log" ] && { echo "--- last 30 lines of $WORK/$1.log" >&2; tail -n 30 "$WORK/$1.log" >&2; }
  die "$2"
}

cmd_up_dir() {
  local src="${1:-}" tag="${2:-}"; [ -n "$src" ] && [ -n "$tag" ] || die "usage: pr-stack.sh up-dir <dir> <tag>"
  box_check_tag "$tag"; preflight; mkdir -p "$WORK"; box_env "$tag" fresh
  box_build "$src" "$tag" "${MODULES[@]}"
  say "infra"
  box_dc -f "$(box_infra)" up -d postgres mongo redis kafka >"$WORK/infra.log" 2>&1 || box_fail infra "infra did not start"
  local i ready=0; for i in $(seq 1 60); do
    if docker exec prreview-mongo-1 mongosh --quiet --eval 1 >/dev/null 2>&1 && docker exec prreview-postgres-1 pg_isready -q >/dev/null 2>&1 \
      && docker exec prreview-kafka-1 /opt/kafka/bin/kafka-broker-api-versions.sh --bootstrap-server localhost:9092 >/dev/null 2>&1; then ready=1; break; fi
    sleep 2
  done
  [ "$ready" = 1 ] || box_fail infra "infra did not become ready"
  : >"$WORK/seed.log"
  bash "$DEV_ENV/seed/kafka/create-topics.sh" </dev/null >>"$WORK/seed.log" 2>&1 || say "WARN: topic creation reported an error (see $WORK/seed.log)"
  { docker cp "$DEV_ENV/seed/mongo/seed-mongo.js" prreview-mongo-1:/tmp/seed-mongo.js \
    && docker exec prreview-mongo-1 mongosh --quiet /tmp/seed-mongo.js </dev/null; } >>"$WORK/seed.log" 2>&1 || box_fail seed "mongo seed failed"
  bash "$DEV_ENV/seed/e2e-provision.sh" </dev/null >>"$WORK/seed.log" 2>&1 || box_fail seed "seed/e2e-provision.sh failed"
  say "voiceLog services"
  box_dc -f "$(box_voicelog)" up -d --no-build --force-recreate heimdall web admin >"$WORK/services.log" 2>&1 || box_fail services "services did not start"
  local ok=1 s
  for s in "heimdall:28082/ums" "web:28080/web" "admin:28081/admin"; do
    if wait_http "http://127.0.0.1:${s#*:}/actuator/health" 100; then say "${s%%:*} healthy"
    else say "FAIL: ${s%%:*} did not become healthy"; box_why "${s%%:*}" "prreview-${s%%:*}-1"; ok=0; fi
  done
  [ "$ok" = 1 ] || die "a service failed to boot; the stack is left up, run down-all to remove it"
  say "ready. web http://127.0.0.1:28080/web  admin :28081/admin  heimdall :28082/ums"
}

cmd_baseline_dir() {
  local src="${1:-}" tag="${2:-}"; [ -n "$src" ] && [ -n "$tag" ] || die "usage: pr-stack.sh baseline-dir <dir> <tag>"
  box_check_tag "$tag"; preflight; mkdir -p "$WORK"; box_env "$tag"
  box_build "$src" "$tag" web
  docker rm -f prreview-baseline-web >/dev/null 2>&1 || true
  PR_TAG="$tag" box_dc -f "$(box_voicelog)" run -d --no-deps --name prreview-baseline-web -p 127.0.0.1:28090:8080 web >/dev/null 2>&1 \
    || die "baseline web did not start"
  wait_http http://127.0.0.1:28090/web/actuator/health 100 || { box_why web prreview-baseline-web; die "baseline web did not become healthy"; }
  say "baseline web ready on http://127.0.0.1:28090/web (same databases as the PR build)"
}

box_prune() {  # <keep GB>: what one review built, then the build cache down to <keep GB>. Never fails down-all.
  # Base images (mongo, kafka, postgres, redis, maven, python) and the prreview-m2 Maven cache are never touched:
  # every review reuses them. Untagged images are removed only if they carry our build label. The build cache is
  # capped, not cleared: Docker drops the least recently used layers first, so the dependency layers every build
  # reuses stay and one PR's own layers go.
  docker image prune -f --filter "label=$BUILD_LABEL" >/dev/null 2>&1 || true
  docker builder prune -f --keep-storage "${1}GB" >/dev/null 2>&1 || true
}

cmd_down_all() {
  local keep="$CACHE_KEEP_GB"
  case "${1:-}" in "") ;; --deep) keep="$CACHE_KEEP_DEEP_GB";; *) die "usage: pr-stack.sh down-all [--deep]";; esac
  case "$keep" in ''|*[!0-9]*) die "the build cache size must be whole GB, got '$keep'";; esac
  mkdir -p "$WORK"; box_env none
  docker rm -f prreview-baseline-web >/dev/null 2>&1 || true
  box_dc -f "$(box_voicelog)" down -v >/dev/null 2>&1 || true
  box_dc -f "$(box_infra)" down -v >/dev/null 2>&1 || true   # -v: the seeded databases do not outlive a review
  local img; while read -r img; do
    [ -n "$img" ] && docker image rm -f "$img" >/dev/null 2>&1 || true
  done < <(docker images --format '{{.Repository}}:{{.Tag}}' 2>/dev/null | grep -E '^prreview-(voicelog-|vylo-chat:)' || true)
  local b; for b in "$WORK"/build-*; do [ -e "$b" ] && box_rm_builds "$b"; done
  rm -rf "$WORK/stack.env" "$WORK/fakeaws"; rm -f "$WORK"/jwt-*
  # Fallback and check: whatever compose did not remove, found by the project label only (never a broader pattern).
  # The Maven cache prreview-m2 is created by `docker run -v`, carries no label, and is skipped here by name anyway.
  local lab="label=com.docker.compose.project=prreview" id v left
  while read -r id; do [ -n "$id" ] && { docker rm -f "$id" >/dev/null 2>&1 || true; }; done < <(docker ps -aq --filter "$lab" 2>/dev/null || true)
  while read -r v; do [ -n "$v" ] && [ "$v" != prreview-m2 ] && { docker volume rm -f "$v" >/dev/null 2>&1 || true; }; done < <(docker volume ls -q --filter "$lab" 2>/dev/null || true)
  docker network rm prreview-net >/dev/null 2>&1 || true
  local err="$WORK/.down-all.err"
  left=$(docker ps -aq --filter "$lab" 2>"$err") || die "down-all could not check the stack: Docker is unreachable ($(head -c 300 "$err" 2>/dev/null))"
  rm -f "$err"
  [ -z "$left" ] || die "down-all: containers of the prreview project are still there after removal: $(echo "$left" | tr '\n' ' ')"
  box_prune "$keep"
  say "stack down, volumes and images removed, build cache capped at ${keep} GB (base images and the prreview-m2 Maven cache are kept)"
}

box_refuse() { die "box mode has no '$1': use up-dir, baseline-dir and down-all"; }

if [ "$BOX" = 1 ]; then
  case "${1:-}" in
    up-dir) shift; cmd_up_dir "$@";; baseline-dir) shift; cmd_baseline_dir "$@";; down-all) shift; cmd_down_all "$@";;
    status) cmd_status;; drafts) cmd_drafts;;
    up|baseline|down) box_refuse "$1";;
    *) sed -n '18,24p' "$0"; exit 2;;
  esac
  exit 0
fi
case "${1:-}" in
  up) shift; cmd_up "$@";; baseline) shift; cmd_baseline "$@";; status) cmd_status;;
  down) shift; cmd_down "$@";; drafts) cmd_drafts;;
  *) sed -n '2,14p' "$0"; exit 2;;
esac
