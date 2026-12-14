#!/usr/bin/env bash
# Admin script: create the Linux user the PR review session runs as, and the runner's state folders. Run on the box as root.
#
#   sudo add-review-user.sh <owner>
#
# <owner> is an existing Linux user (the person the agent reviews for, e.g. dhrutiman). The review user is <owner>-review:
# no password, home mode 700, in the docker group ONLY when REVIEW_STACK=1 in /etc/claude-code/review-runner.env, and no GitHub, Jira or LiteLLM credential.
#
# Root never writes into, or trusts, anything the review user can write (it runs untrusted PR code): this script touches
# the review user's home only to chmod 700 it right after useradd made it. The skill is read from the root-owned
# /usr/local/share/claude-agent/review, the token lives root-only in /var/lib/claude-review/<owner>/ (see set-review-token.sh).
# Safe to run again. Test-only overrides (honoured only with REVIEW_SKIP_ROOT_CHECK=1): REVIEW_ADMIN_ROOT, REVIEW_TEST_PATH.
set -euo pipefail
if [ -z "${_RT_CLEAN:-}" ]; then   # a clean, fixed environment: nothing from the caller's shell reaches this script
  pass=(); if [ "${REVIEW_SKIP_ROOT_CHECK:-}" = 1 ]; then for v in REVIEW_SKIP_ROOT_CHECK REVIEW_ADMIN_ROOT REVIEW_TEST_PATH STUB_LOG; do [ -z "${!v:-}" ] || pass+=("$v=${!v}"); done; fi
  P=/usr/sbin:/usr/bin:/sbin:/bin; [ -z "${REVIEW_TEST_PATH:-}" ] || [ "${REVIEW_SKIP_ROOT_CHECK:-}" != 1 ] || P=$REVIEW_TEST_PATH
  exec env -i _RT_CLEAN=1 PATH="$P" HOME=/root LANG=C.UTF-8 ${pass[@]+"${pass[@]}"} bash "$0" "$@"
fi
[ "${REVIEW_SKIP_ROOT_CHECK:-}" = 1 ] || [ "$(id -u)" = 0 ] || { echo "run with sudo" >&2; exit 1; }
OWNER=${1:-}
[ $# = 1 ] && [[ $OWNER =~ ^[a-z][a-z0-9_-]{1,19}$ ]] || { echo "usage: $0 <owner>   (owner: a-z 0-9 _ -, 2-20 chars)" >&2; exit 64; }
id "$OWNER" >/dev/null 2>&1 || { echo "no Linux user $OWNER" >&2; exit 1; }
REVIEW=$OWNER-review
X=${REVIEW_ADMIN_ROOT:-}
HOME_DIR=$X/home/$REVIEW; LOG=$X/var/log/claude-agent/$REVIEW.jsonl; STATE=$X/var/lib/claude-review/$OWNER

if ! id "$REVIEW" >/dev/null 2>&1; then
  existed=0; [ ! -d "$HOME_DIR" ] || existed=1
  useradd -m -s /bin/bash -c "PR review session for $OWNER" "$REVIEW"
  usermod -L "$REVIEW"        # no password
  [ "$existed" = 1 ] || chmod 700 "$HOME_DIR"
fi

# the guard's audit hook writes here (same as add-colleague.sh); the folder is root's, so the review user cannot swap the file
install -d -m 711 "$(dirname "$LOG")"
if [ ! -f "$LOG" ]; then install -m 600 /dev/null "$LOG"; chown "$REVIEW:$REVIEW" "$LOG"; fi

# the runner's state for this owner: root-owned paths only; the token (600) goes here too
install -d -m 711 "$X/var/lib/claude-review" "$STATE" "$STATE/runs"
install -d -m 700 "$STATE/inbox"

# An org-plan account makes Claude skip /etc/claude-code/managed-settings.json, guard and audit hooks included; the
# box's own tool writes the same rules into the review user's settings, root-owned and immutable (as for colleagues).
LOCK=$X/usr/local/bin/lock-box-rules
if [ -x "$LOCK" ]; then
  "$LOCK" "$REVIEW" || echo "warning: could not lock the box rules for $REVIEW; run: sudo lock-box-rules $REVIEW" >&2
else
  echo "warning: lock-box-rules is not installed; run install-box.sh, then: sudo lock-box-rules $REVIEW" >&2
fi

STACK=0   # REVIEW_STACK from the runner's env file: same KEY=VALUE reading as the runner (last line wins, truthy 1/true/yes)
if [ -f "$X/etc/claude-code/review-runner.env" ]; then
  v=$(sed -n 's/^[[:space:]]*REVIEW_STACK[[:space:]]*=[[:space:]]*//p' "$X/etc/claude-code/review-runner.env" | tail -n 1 | tr -d '[:space:]' | tr 'A-Z' 'a-z')
  case $v in 1|true|yes) STACK=1 ;; esac
fi
if [ "$STACK" = 1 ]; then
  usermod -aG docker "$REVIEW"
  echo "$REVIEW is in the docker group: review sessions can run the test stack. Docker is root-equivalent on this box (risk R1b, accepted 29 Nov)."
else
  # Switching the stack off must also take the Docker access away (root-equivalent, R1b).
  gpasswd -d "$REVIEW" docker >/dev/null 2>&1 || true   # not a member, or no docker group: nothing to remove
  echo "$REVIEW is not in the docker group (REVIEW_STACK is off): removed it if it was a member."
  echo "To let reviews run the test stack: set REVIEW_STACK=1 in /etc/claude-code/review-runner.env, rerun this script, restart claude-review-runner."
fi

HAVE_CLAUDE=0; [ -x "$HOME_DIR/.local/bin/claude" ] || [ -x /usr/local/bin/claude ] && HAVE_CLAUDE=1 || true
echo "Review user $REVIEW is ready (no password)."
[ "$HAVE_CLAUDE" = 1 ] || echo "Next: install Claude Code for $REVIEW:  sudo runuser -u $REVIEW -- env HOME=/home/$REVIEW sh -c 'curl -fsSL https://claude.ai/install.sh | bash'"
cat <<MSG
Next: sudo set-review-token.sh $OWNER      (the value of 'claude setup-token' run on $OWNER's Claude account)
Then: sudo systemctl enable --now claude-review-runner      (REVIEW_DRY_RUN=1 in /etc/claude-code/review-runner.env until you switch it off)
MSG
