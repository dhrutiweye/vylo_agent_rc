# Review runner: skill

This folder is the box's versioned copy of the `voicelog-pr-review` skill that the PR review runner uses.

- The skill lives in `skill/voicelog-pr-review/` (`SKILL.md`, `references/`, `scripts/`).
- The Mac copy at `~/.claude/skills/voicelog-pr-review` stays as it is for now.
- Changes meant for the box go here, in this bundle copy. This is the copy the box runs.
- The review stack's harness has no settings-catalog seed yet (voiceLog #775 adds one). Until then the endpoints that read settings (`/api/v1/info`, `/api/v1/vocabulary`) return 500 "settings catalog unavailable". A review must not report that as a PR finding.
