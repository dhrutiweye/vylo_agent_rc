#!/usr/bin/env bash
# Admin script: create the Linux user the PR review session runs as, and the runner's state folders. Run on the box as root.
#
#   sudo add-review-user.sh <owner>
#
# <owner> is an existing Linux user (the person the agent reviews for, e.g. dhrutiman). The review user is <owner>-review:
# no password, home mode 700, NOT in the docker group (Plan 2 decides that), and no GitHub, Jira or LiteLLM credential.
# Safe to run again: it refreshes the skill copy and changes nothing else. Test-only overrides: REVIEW_ADMIN_ROOT (a
# prefix for /home, /var and /usr/local/share), REVIEW_SKIP_ROOT_CHECK=1.
set -euo pipefail
[ "${REVIEW_SKIP_ROOT_CHECK:-}" = 1 ] || [ "$(id -u)" = 0 ] || { echo "run with sudo" >&2; exit 1; }
OWNER=${1:-}
[ $# = 1 ] && [[ $OWNER =~ ^[a-z][a-z0-9_-]{1,19}$ ]] || { echo "usage: $0 <owner>   (owner: a-z 0-9 _ -, 2-20 chars)" >&2; exit 64; }
id "$OWNER" >/dev/null 2>&1 || { echo "no Linux user $OWNER" >&2; exit 1; }
REVIEW=$OWNER-review
X=${REVIEW_ADMIN_ROOT:-}
HOME_DIR=$X/home/$REVIEW; CL=$HOME_DIR/.claude
SHARE=$X/usr/local/share/claude-agent/review; LOG=$X/var/log/claude-agent/$REVIEW.jsonl
STATE=$X/var/lib/claude-review/$OWNER
[ -d "$SHARE/skill/voicelog-pr-review" ] || { echo "the review files are not installed: run install-box.sh first" >&2; exit 1; }

if ! id "$REVIEW" >/dev/null 2>&1; then
  useradd -m -s /bin/bash -c "PR review session for $OWNER" "$REVIEW"
  usermod -L "$REVIEW"        # no password
fi
chmod 700 "$HOME_DIR"
install -d -m 700 "$CL"; chown "$REVIEW:$REVIEW" "$CL"

# the skill: a root-owned copy the review user can read but not change (re-running refreshes it)
mkdir -p "$CL/skills"; chown root:root "$CL/skills"; chmod 755 "$CL/skills"
rm -rf "$CL/skills/voicelog-pr-review"
cp -R "$SHARE/skill/voicelog-pr-review" "$CL/skills/voicelog-pr-review"
chown -R root:root "$CL/skills/voicelog-pr-review"
find "$CL/skills/voicelog-pr-review" -type d -exec chmod 755 {} +
find "$CL/skills/voicelog-pr-review" -type f -exec chmod 644 {} +
find "$CL/skills/voicelog-pr-review/scripts" -type f -exec chmod 755 {} +
install -m 644 "$SHARE/UNATTENDED.md" "$CL/UNATTENDED.md"; chown root:root "$CL/UNATTENDED.md"

# the guard's audit hook writes here (same as add-colleague.sh)
install -d -m 711 "$(dirname "$LOG")"
if [ ! -f "$LOG" ]; then install -m 600 /dev/null "$LOG"; chown "$REVIEW:$REVIEW" "$LOG"; fi

# the runner's state for this owner: root only, the review user cannot read the inbox
install -d -m 711 "$X/var/lib/claude-review" "$STATE" "$STATE/runs"
install -d -m 700 "$STATE/inbox"
chown root:root "$STATE" "$STATE/runs" "$STATE/inbox"

cat <<MSG
Review user $REVIEW is ready (no password, not in the docker group).
Next: sudo set-review-token.sh $OWNER      (the value of 'claude setup-token' run on $OWNER's Claude account)
Then: sudo systemctl enable --now claude-review-runner      (REVIEW_DRY_RUN=1 in /etc/claude-code/review-runner.env until you switch it off)
MSG
