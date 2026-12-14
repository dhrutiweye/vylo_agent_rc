#!/usr/bin/env bash
# Set the staging LiteLLM key an owner's PR-review runner gives its model proxy (AudioVerse PRs). Run on the box as root.
#
#   sudo set-review-llm-key.sh OWNER [--key-file FILE] [--upstream URL] [--yes]
#
# Writes /var/lib/claude-review/OWNER/staging-litellm-key (root, mode 600, replaced atomically). The runner mounts it
# read-only into the proxy container and never reads it except to refuse publishing it. The key is read at a hidden
# prompt (or the first line of FILE) and checked BEFORE anything is written, with one tiny POST /v1/messages to
# bedrock-global-anthropic-claude-haiku-4-5 (max_tokens 1): 200 writes, 401/403 refuses, anything else refuses unless
# --yes. The key never appears on a command line (the check's headers come from a mode-600 file).
# Tests only: REVIEW_STATE_DIR (default /var/lib/claude-review), LITELLM_NO_CHECK=1 (skip the gateway check), TEST_NO_ROOT=1.
set -uo pipefail
umask 077
STATE=${REVIEW_STATE_DIR:-/var/lib/claude-review}
die() { echo "set-review-llm-key: $*" >&2; exit 1; }

OWNER="" KEY_FILE="" YES="" UPSTREAM="https://litellm.staging-we.com"
while [ $# -gt 0 ]; do
  case "$1" in
    --key-file) KEY_FILE=${2:?--key-file needs a path}; shift 2 ;;
    --upstream) UPSTREAM=${2:?--upstream needs a URL}; shift 2 ;;
    --yes|-y) YES=1; shift ;;
    -h|--help) sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    -*) die "unknown argument $1" ;;
    *) [ -z "$OWNER" ] || die "one owner only"; OWNER=$1; shift ;;
  esac
done
[ -n "$OWNER" ] || die "usage: set-review-llm-key.sh OWNER [--key-file FILE] [--upstream URL] [--yes]"
[[ $OWNER =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] || die "not a user name: $OWNER"
[[ $UPSTREAM =~ ^https?://[A-Za-z0-9.-]+(:[0-9]+)?$ ]] || die "not a gateway URL (scheme://host[:port], no path): $UPSTREAM"
[ -n "${TEST_NO_ROOT:-}" ] || [ "$(id -u)" = 0 ] || die "run it as root (sudo)"
cd /

if [ -n "$KEY_FILE" ]; then IFS= read -r KEY <"$KEY_FILE" || true
else read -r -s -p "Staging LiteLLM key for $OWNER's review runner (hidden): " KEY; echo; fi
KEY=${KEY//[[:space:]]/}
[ -n "$KEY" ] || die "no key entered; nothing changed"
[[ $KEY =~ ^[A-Za-z0-9._-]+$ ]] || die "the key has unexpected characters; nothing changed"

if [ -z "${LITELLM_NO_CHECK:-}" ]; then
  hdr=$(mktemp) || die "cannot make a temp file"
  trap 'rm -f "$hdr"' EXIT
  printf 'x-api-key: %s\nauthorization: Bearer %s\ncontent-type: application/json\nanthropic-version: 2023-06-01\n' \
    "$KEY" "$KEY" >"$hdr"
  body='{"model":"bedrock-global-anthropic-claude-haiku-4-5","max_tokens":1,"messages":[{"role":"user","content":"hi"}]}'
  code=$(curl -s -m 30 -o /dev/null -w '%{http_code}' -X POST -H "@$hdr" --data "$body" "$UPSTREAM/v1/messages")
  rm -f "$hdr"
  case "$code" in
    200) echo "gateway $UPSTREAM accepts the key." ;;
    401|403) die "gateway $UPSTREAM rejected the key (HTTP $code); nothing changed" ;;
    *) echo "could not confirm the key with $UPSTREAM (HTTP ${code:-none})."
       [ -n "$YES" ] || die "nothing changed (use --yes to write it anyway)" ;;
  esac
fi

dir=$STATE/$OWNER
[ -d "$dir" ] || { mkdir -p "$dir" && chmod 711 "$dir" || die "cannot create $dir"; }
tmp=$(mktemp "$dir/.staging-litellm-key.XXXXXX") || die "cannot write in $dir"
{ printf '%s\n' "$KEY" >"$tmp" \
  && { [ -n "${TEST_NO_ROOT:-}" ] || chown root:root "$tmp"; } \
  && chmod 600 "$tmp" && mv -f "$tmp" "$dir/staging-litellm-key"; } \
  || { rm -f "$tmp"; die "could not write the key file"; }
echo "wrote $dir/staging-litellm-key (600). The next AudioVerse review run uses it."
