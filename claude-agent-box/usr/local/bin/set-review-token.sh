#!/usr/bin/env bash
# Admin script: store the review user's Claude token. Run on the box as root.
#
#   sudo set-review-token.sh <owner>                       hidden prompt
#   sudo set-review-token.sh --token-file FILE <owner>     read the token from a root-owned, mode 600 file (delete it yourself)
#
# The token is the value of `claude setup-token` (a year-long token for headless runs). It is tried with one real
# `claude -p` call as <owner>-review BEFORE it is stored; if Claude refuses it, nothing changes. It is stored only in
# /var/lib/claude-review/<owner>/review-token (root, mode 600); the runner hands it to the review unit as a systemd
# credential. Root never writes into or trusts anything the review user owns: root's PATH is fixed (the review user's
# directories are never added), root's environment is cleared, and the validation child builds the review user's own
# environment itself. The token reaches Claude on the child's stdin and then its environment, never in any argv.
# Test-only overrides (honoured only with REVIEW_SKIP_ROOT_CHECK=1): REVIEW_ADMIN_ROOT, REVIEW_LIB, REVIEW_TEST_PATH.
set -euo pipefail
if [ -z "${_RT_CLEAN:-}" ]; then   # a clean, fixed environment: nothing from the caller's shell (ANTHROPIC_API_KEY...) reaches Claude
  pass=(); if [ "${REVIEW_SKIP_ROOT_CHECK:-}" = 1 ]; then for v in REVIEW_SKIP_ROOT_CHECK REVIEW_ADMIN_ROOT REVIEW_LIB REVIEW_TEST_PATH STUB_LOG; do [ -z "${!v:-}" ] || pass+=("$v=${!v}"); done; fi
  P=/usr/sbin:/usr/bin:/sbin:/bin; [ -z "${REVIEW_TEST_PATH:-}" ] || [ "${REVIEW_SKIP_ROOT_CHECK:-}" != 1 ] || P=$REVIEW_TEST_PATH
  exec env -i _RT_CLEAN=1 PATH="$P" HOME=/root LANG=C.UTF-8 ${pass[@]+"${pass[@]}"} bash "$0" "$@"
fi
[ "${REVIEW_SKIP_ROOT_CHECK:-}" = 1 ] || [ "$(id -u)" = 0 ] || { echo "run with sudo" >&2; exit 1; }
cd /
TOKEN_FILE=""; OWNER=""
while [ $# -gt 0 ]; do
  case "$1" in
    --token-file) TOKEN_FILE=${2:?--token-file needs a path}; shift 2 ;;
    -*) echo "unknown option $1" >&2; exit 64 ;;
    *) [ -z "$OWNER" ] || { echo "usage: $0 [--token-file FILE] <owner>" >&2; exit 64; }; OWNER=$1; shift ;;
  esac
done
[[ $OWNER =~ ^[a-z][a-z0-9_-]{1,19}$ ]] || { echo "usage: $0 [--token-file FILE] <owner>" >&2; exit 64; }
REVIEW=$OWNER-review
id "$REVIEW" >/dev/null 2>&1 || { echo "no Linux user $REVIEW (add-review-user.sh $OWNER creates it)" >&2; exit 1; }
X=${REVIEW_ADMIN_ROOT:-}; STATE=$X/var/lib/claude-review/$OWNER; LIB=${REVIEW_LIB:-/usr/local/lib/claude-agent}
ME=$(id -u)
st() { stat -c "$1" "$3" 2>/dev/null || stat -f "$2" "$3"; }   # GNU, then BSD

# the state folder must be a real directory owned by root: the token is written there as root
{ [ -d "$STATE" ] && [ ! -L "$STATE" ] && [ "$(st %u %u "$STATE")" = "$ME" ]; } \
  || { echo "$STATE is not a root-owned directory (run add-review-user.sh $OWNER first)" >&2; exit 1; }

if [ -n "$TOKEN_FILE" ]; then
  { [ -f "$TOKEN_FILE" ] && [ ! -L "$TOKEN_FILE" ] && [ "$(st %u %u "$TOKEN_FILE")" = "$ME" ] && [ $((0$(st %a %Lp "$TOKEN_FILE") & 077)) = 0 ]; } \
    || { echo "$TOKEN_FILE must be a root-owned file that no group or other can read (chmod 600)" >&2; exit 1; }
  IFS= read -r TOKEN <"$TOKEN_FILE" || true
else read -r -s -p "Claude token for $REVIEW (hidden): " TOKEN; echo; fi
TOKEN=${TOKEN//[[:space:]]/}
[ -n "$TOKEN" ] || { echo "no token entered" >&2; exit 1; }

# check it: one tiny real call as the review user; its environment is built in the child, the token comes on stdin
OUT=$(mktemp); trap 'rm -f "$OUT"' EXIT
RH=/home/$REVIEW; [ -z "${REVIEW_ADMIN_ROOT:-}" ] || RH=$X/home/$REVIEW
CPATH="$RH/.local/bin:/usr/local/bin:/usr/bin:/bin"; [ -z "${REVIEW_TEST_PATH:-}" ] || CPATH="$REVIEW_TEST_PATH:$CPATH"
rc=0
printf '%s\n' "$TOKEN" | timeout 90 runuser -u "$REVIEW" -- env -i HOME="$RH" USER="$REVIEW" LOGNAME="$REVIEW" PATH="$CPATH" \
  sh -c 'IFS= read -r CLAUDE_CODE_OAUTH_TOKEN; export CLAUDE_CODE_OAUTH_TOKEN; exec claude -p ok --output-format json --max-turns 1 </dev/null' \
  >"$OUT" 2>/dev/null || rc=$?
if [ "$rc" = 127 ]; then echo "claude is not installed for $REVIEW; install Claude Code for it first. Nothing was changed." >&2; exit 1; fi
KIND=$(python3 -I -c 'import sys; sys.path.insert(0, sys.argv[1]); import review_session; print(review_session.classify(int(sys.argv[2]), sys.stdin.read()))' "$LIB" "$rc" <"$OUT") || KIND=failed
if [ "$KIND" != ok ]; then echo "Token refused ($KIND). Nothing was changed." >&2; exit 1; fi

# store: root-only folder, a temp file made 600, then moved into place
umask 077
TMP=$(mktemp "$STATE/.review-token.XXXXXX")
printf '%s' "$TOKEN" >"$TMP"; chmod 600 "$TMP"
mv -f "$TMP" "$STATE/review-token"
unset TOKEN
echo "Review token stored. It lasts about a year; rerun this script with a new \`claude setup-token\` value before then."
