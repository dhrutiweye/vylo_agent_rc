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

The runner takes the stack down (`pr-stack.sh down-all`) after every run and when it starts, if no review is running. It also takes a leftover stack down once when a run is held back by the memory or disk gate and nothing is running. `down-all` sweeps by the `prreview` compose label and fails (non-zero, logged) if any `prreview` container is still there.

To turn the stack off again: set `REVIEW_STACK=0` in `/etc/claude-code/review-runner.env`, run `sudo add-review-user.sh dhrutiman` again (it now removes `dhrutiman-review` from the `docker` group) and restart `claude-review-runner`.

Teardown covers only the `prreview` compose project and the named `prreview` objects (network, baseline container, `prreview-voicelog-*` images). A container a session starts some other way (a plain `docker run -d`, another compose project) survives it; that is inherent to R1b.

The Maven cache volume `prreview-m2` is shared by all PRs and is never removed by teardown. A PR could plant artefacts in it that a later PR's build uses (within R1b: the session already has Docker). Prune it by hand if it grows: `docker volume rm prreview-m2`.

Risk R1b: docker is root-equivalent on this box, and the review user can now use it (accepted 29 Nov).

## Other repos and your own PRs

- Add a repo to `REVIEW_REPOS` (comma separated) to review it, then restart `claude-review-runner` and
  `claude-agent-bridge` (the bot checks the list too). Only `REVIEW_STACK_REPOS` (voiceLog) runs on the test stack;
  any other repo is reviewed by reading, its report says "no test stack for <repo>", and it never waits on the
  memory gate.
- You may send "review <link>" for your own PR, a draft included. GitHub lets nobody approve or request changes on
  their own PR, so it is posted as a comment and nothing is offered to approve. Colleagues still cannot queue your
  PRs, and the poll never re-reviews them on its own (a push during the review you asked for is still reviewed).
