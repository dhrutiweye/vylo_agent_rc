#!/usr/bin/env bash
# av-test.sh <src-root> <target> [probe.py ...] [--only <path>...] — Level 1: one AudioVerse pytest suite in a
# throwaway container. <target> is an app (<app> or apps/<app>) or a lib (libs/<lib>); av-affected.sh lists the ones
# a PR needs. No Docker socket, no keys. Tests that need testcontainers error here: that is expected.
#   Probes (your own tests for your findings) are copied into <target>/tests/review_probes/ in the container's
#   copy only, never into the PR. --only limits pytest to the given paths (relative to <target>).
#   Python: the target's Dockerfile FROM python:..., else the first version in its requires-python, else 3.12.
# Exit: pytest's code; 3 = dependencies did not install ("av-test: not run: ..."); 2 = bad arguments, not on the review
# box stack (PR_STACK_PROJECT=prreview), or a Maven build / another av-test is running (memory).
set -uo pipefail
[ "$#" -ge 2 ] || { echo "usage: av-test.sh <src-root> <app|libs/lib> [probe.py ...] [--only <path>...]" >&2; exit 2; }
[ "${PR_STACK_PROJECT:-}" = prreview ] || { echo "av-test: needs PR_STACK_PROJECT=prreview (it must run inside the review runner's memory gate)" >&2; exit 2; }
if [ -n "$(docker ps -q --filter 'name=^prreview-av-test-' 2>/dev/null)" ]; then
  echo "av-test: another av-test container is running; wait for it (never two at once)" >&2; exit 2; fi
# Only the review stack's own build (it mounts the prreview-m2 cache): a colleague's Maven build on this shared
# Docker host is not ours to wait for.
if docker ps --filter volume=prreview-m2 --format '{{.Image}}' 2>/dev/null | grep -q '^maven:'; then
  echo "av-test: a Maven build is running (memory); wait for it to finish, then retry" >&2; exit 2; fi
SRC="$1"; TGT="$2"; shift 2
case "$TGT" in libs/*|apps/*) ;; *) TGT="apps/$TGT";; esac
case "$TGT" in apps/*/*|libs/*/*|*..*|*[!A-Za-z0-9_./-]*) echo "av-test: bad target '$TGT'" >&2; exit 2;; esac
[ -d "$SRC/$TGT" ] || { echo "usage: av-test.sh <src-root> <app|libs/lib> [probe.py ...] [--only <path>...]  (no $SRC/$TGT)" >&2; exit 2; }
PROBES=(); ONLY=(); mode=probe
for a in "$@"; do
  if [ "$a" = --only ]; then mode=only; continue; fi
  if [ "$mode" = only ]; then ONLY+=("$a"); else [ -f "$a" ] || { echo "av-test: no such probe: $a" >&2; exit 2; }; PROBES+=("$a"); fi
done
IMG=$(sed -nE 's/^FROM[[:space:]]+(python:[^[:space:]]+).*/\1/p' "$SRC/$TGT/Dockerfile" 2>/dev/null | head -1)
if [ -z "$IMG" ]; then   # no Dockerfile (a lib, eval_harness): the lowest Python its pyproject allows
  PYV=$(sed -nE 's/^[[:space:]]*requires-python[[:space:]]*=[^0-9]*([0-9]+\.[0-9]+(\.[0-9]+)?).*/\1/p' "$SRC/$TGT/pyproject.toml" 2>/dev/null | head -1)
  [ -n "$PYV" ] && IMG="python:$PYV-slim"
fi
IMG="${IMG:-python:3.12-slim}"
STAGE=$(mktemp -d); trap 'rm -rf "$STAGE"' EXIT
mkdir -p "$STAGE/apps"
[ -d "$SRC/libs" ] && cp -R "$SRC/libs" "$STAGE/libs"
case "$TGT" in apps/*) cp -R "$SRC/$TGT" "$STAGE/$TGT";; esac
if [ "${#PROBES[@]}" -gt 0 ]; then
  mkdir -p "$STAGE/$TGT/tests/review_probes"; : >"$STAGE/$TGT/tests/review_probes/__init__.py"
  for p in "${PROBES[@]}"; do cp "$p" "$STAGE/$TGT/tests/review_probes/"; done
fi
# $ONLY paths are quoted for the container's shell
PYT=""; for o in "${ONLY[@]+"${ONLY[@]}"}"; do PYT="$PYT $(printf '%q' "$o")"; done
# A lib has no dev group and no pytest of its own: --with dev only where the group exists, pytest added if missing.
INNER='mkdir /w && cd /w && tar x && cd '"$TGT"' || exit 4
DEV=""; grep -qE "^\[tool\.poetry\.group\.dev" pyproject.toml && DEV="--with dev"
if ! ( timeout 900 pip install -q poetry==2.1.3 && poetry config virtualenvs.create false && timeout 900 poetry install -q $DEV \
       && { python -c "import pytest" 2>/dev/null || timeout 300 pip install -q pytest; } ) >/tmp/install.log 2>&1; then
  echo "av-test: not run: dependency install failed"; tail -n 20 /tmp/install.log; exit 3
fi
timeout 1500 python -m pytest -q -p no:cacheprovider -o log_cli=false -rfE'"$PYT"'
rc=$?
echo "av-test: errors from tests that need Docker (testcontainers) are expected here"
exit $rc'
tar -c -C "$STAGE" . | docker run -i --rm --name "prreview-av-test-$$" --label com.docker.compose.project=prreview --memory 2g --cpus 2 --pids-limit 512 "$IMG" bash -c "$INNER"
exit "${PIPESTATUS[1]}"
