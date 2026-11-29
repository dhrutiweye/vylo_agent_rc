#!/usr/bin/env bash
# Admin script: store the review user's Claude token. Run on the box as root.
#
#   sudo set-review-token.sh <owner>                       hidden prompt
#   sudo set-review-token.sh --token-file FILE <owner>     read the token from a file (delete the file yourself)
#
# The token is the value of `claude setup-token` (a year-long token for headless runs). It is tried with one real
# `claude -p` call as <owner>-review BEFORE it is stored; if Claude refuses it, nothing changes. It is stored only in
# /home/<owner>-review/.claude/review-token (mode 600) and is never printed, logged or put in argv: Claude gets it in
# its environment. `runuser -u USER --preserve-environment -- claude ...` carries an exported variable across and the
# variable never appears in any command line (unlike `runuser ... env VAR=value claude`, whose argv would show it).
# Test-only overrides: REVIEW_ADMIN_ROOT (prefix for /home), REVIEW_LIB (where review_session.py is), REVIEW_SKIP_ROOT_CHECK=1.
set -euo pipefail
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
HOME_DIR=${REVIEW_ADMIN_ROOT:-}/home/$REVIEW; LIB=${REVIEW_LIB:-/usr/local/lib/claude-agent}

if [ -n "$TOKEN_FILE" ]; then IFS= read -r TOKEN <"$TOKEN_FILE" || true
else read -r -s -p "Claude token for $REVIEW (hidden): " TOKEN; echo; fi
TOKEN=${TOKEN//[[:space:]]/}
[ -n "$TOKEN" ] || { echo "no token entered" >&2; exit 1; }

# check it: one tiny real call; the token is only in the environment
OUT=$(mktemp); trap 'rm -f "$OUT"' EXIT
export CLAUDE_CODE_OAUTH_TOKEN=$TOKEN HOME=$HOME_DIR PATH="$HOME_DIR/.local/bin:$PATH:/usr/local/bin"   # keep root's PATH (runuser is in /usr/sbin); add where claude lives
rc=0
runuser -u "$REVIEW" --preserve-environment -- claude -p ok --output-format json --max-turns 1 >"$OUT" 2>/dev/null </dev/null || rc=$?
KIND=$(python3 -I -c 'import sys; sys.path.insert(0, sys.argv[1]); import review_session; print(review_session.classify(int(sys.argv[2]), sys.stdin.read()))' "$LIB" "$rc" <"$OUT") || KIND=failed
if [ "$KIND" != ok ]; then
  unset CLAUDE_CODE_OAUTH_TOKEN
  echo "Token refused ($KIND). Nothing was changed." >&2; exit 1
fi

# store: a temp file in the review user's .claude, 600, then move it into place
TMP=$(mktemp "$HOME_DIR/.claude/.review-token.XXXXXX")
chmod 600 "$TMP"; printf '%s' "$TOKEN" >"$TMP"; chown "$REVIEW:$REVIEW" "$TMP"
mv -f "$TMP" "$HOME_DIR/.claude/review-token"
unset TOKEN CLAUDE_CODE_OAUTH_TOKEN
echo "Review token stored. It lasts about a year; rerun this script with a new \`claude setup-token\` value before then."
