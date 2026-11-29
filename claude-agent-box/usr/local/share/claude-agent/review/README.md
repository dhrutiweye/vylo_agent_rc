# Review runner: skill

This folder is the box's versioned copy of the `voicelog-pr-review` skill that the PR review runner uses.

- The skill lives in `skill/voicelog-pr-review/` (`SKILL.md`, `references/`, `scripts/`).
- The Mac copy at `~/.claude/skills/voicelog-pr-review` stays as it is for now.
- Changes meant for the box go here, in this bundle copy. This is the copy the box runs.
- The review stack's harness has no settings-catalog seed yet (voiceLog #775 adds one). Until then the endpoints that read settings (`/api/v1/info`, `/api/v1/vocabulary`) return 500 "settings catalog unavailable". A review must not report that as a PR finding.

## Turning the test stack on

Reviews run without the stack until you switch it on. Steps:

1. Set `REVIEW_STACK=1` in `/etc/claude-code/review-runner.env`. `REVIEW_MIN_MEM_GB` (6) and `REVIEW_MIN_DISK_GB` (10) hold a run back until that much memory and disk are free.
2. Run `sudo add-review-user.sh dhrutiman`. It adds `dhrutiman-review` to the `docker` group.
3. Run `sudo systemctl restart claude-review-runner`.
4. The first build needs the `maven:3.9-eclipse-temurin-21` image. It is already pulled on the box.

The runner takes the stack down (`pr-stack.sh down-all`) after every run and when it starts, if no review is running.

Risk R1b: docker is root-equivalent on this box, and the review user can now use it (accepted 29 Nov).
