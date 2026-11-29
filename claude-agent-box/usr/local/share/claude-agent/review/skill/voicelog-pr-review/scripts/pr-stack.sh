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
set -euo pipefail

VL_REPO="${VL_REPO:-$HOME/Documents/code/vylo/voiceLog}"
AV_REPO="${AV_REPO:-$HOME/Documents/code/python/AudioVerse}"
DEV_ENV="${DEV_ENV:-$HOME/Documents/code/server/vylo-dev-env}"
DRAFTS="${DRAFTS:-$HOME/Documents/code/vylo/drafts}"
WORK="${PR_REVIEW_WORK:-$HOME/.cache/vylo-pr-review}"
MIN_FREE_GB="${MIN_FREE_GB:-10}"
MODULES=(web admin heimdall)

die()  { echo "pr-stack: $*" >&2; exit 1; }
say()  { echo "[pr-stack] $*"; }
free_gb() { df -k "$HOME" | awk 'NR==2 {printf "%d", $4/1024/1024}'; }
# stdin closed on purpose: `docker compose run` otherwise eats the rest of a heredoc script.
dc()   { (cd "$DEV_ENV" && docker compose --env-file .env "$@" </dev/null); }

preflight() {
  docker images >/dev/null 2>&1 || die "Docker is not healthy. If it reports input/output errors, free disk space, then: colima stop && colima start"
  local g; g=$(free_gb)
  [ "$g" -ge "$MIN_FREE_GB" ] || die "only ${g} GB free on this Mac; builds need ~${MIN_FREE_GB} GB. A full disk corrupts the Colima VM. Free space first (docker builder prune -af; colima ssh -- sudo fstrim -av)."
  [ -f "$DEV_ENV/.env" ] || die "$DEV_ENV/.env is missing"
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
  local i c; for i in $(seq 1 "${2:-60}"); do c=$(curl -s -o /dev/null -w '%{http_code}' "$1" || true); [ "$c" = 200 ] && return 0; sleep 3; done; return 1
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
  docker ps -a --format '{{.Names}}\t{{.Image}}\t{{.Status}}' | grep -E 'vylo-dev|voicelog|stt-dev|audioverse|prreview' || echo "(no stack containers)"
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

case "${1:-}" in
  up) shift; cmd_up "$@";; baseline) shift; cmd_baseline "$@";; status) cmd_status;;
  down) shift; cmd_down "$@";; drafts) cmd_drafts;;
  *) sed -n '2,14p' "$0"; exit 2;;
esac
