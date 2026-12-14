---
status: proposed
date: 2026-11-29
---

# ADR-AGENTBOX-0001: The review runner approves one commit, on its owner's Chat yes

Spec: `docs/superpowers/specs/2026-11-29-pr-review-agent-design.md` (D1, R1, R1b, R9, section 8.6).

## Context

The agent box's standing rule is that agents never approve or merge. The PR review runner reviews PRs for
Dhrutiman (the owner) with a headless Claude session. A review that cannot lead to an approval is half of the job,
and on `master` one approving review satisfies the branch rule, so an approval is a merge decision.

## Decision

The rule changes from "agents never approve or merge" to:

**An agent never approves. The review runner approves exactly one commit, on its owner's Chat yes, after its own
head, window and confirm checks.**

- The runner's code, not a model, posts the approval. It pins the head SHA the owner was offered, re-reads the PR
  immediately before posting, and refuses if the head moved, the offer is older than the window (3 days), or the PR
  is closed or merged. An offer with blockers needs a second, explicit `yes N`.
- Review sessions are denied all posting. The guard (`claude-guard.sh`, review mode) refuses anything that posts or pushes
  to GitHub, Jira or Confluence from a review session. The runner posts the review text from `result.json` itself.
- `gh pr review --approve` stays denied for every model session on the box, review sessions and colleagues' agents
  alike.
- The review session holds no GitHub, Jira or LiteLLM credential. Its only secret is its own Claude token, stored
  root-only under `/var/lib/claude-review/<owner>/` and handed to the unit as a systemd credential. Root never writes
  into or trusts anything under the review user's home, and the skill is read from the root-owned `/usr/local/share`.
- `REVIEW_DRY_RUN=1` is the default: nothing is posted to GitHub, and the would-be review goes to the owner's Chat
  marked `[dry run]`.

## Consequences

- An approval merges on `master` (one approving review is required there). Every "approve N" is a merge decision,
  and the Chat message says so.
- `DRY_RUN` is on until the admin sets `REVIEW_DRY_RUN=0` in `/etc/claude-code/review-runner.env`. The installer
  never overwrites that file.
- The runner is installed but not started: `add-review-user.sh <owner>`, `set-review-token.sh <owner>`, then
  `systemctl enable --now claude-review-runner`.
- **R1 Prompt injection.** PR text, comments, test output and the PR's own build code are untrusted. The session has
  no credentials, approval needs the owner's Chat yes, and the runner reads only `result.json`. An injected PR could
  still shape the text of the review posted under the owner's name. Accepted for now; revisit if it happens.
- **R1b The `docker` group is effectively root.** PR code run with Docker access can escape and read any user's
  secrets on the box, the owner's tokens included. This is the box's existing posture for every colleague, but this
  flow runs other people's code there by design. The review user is not in the `docker` group until Plan 2 decides;
  options for later are rootless Docker for the review user or a separate review machine.
- **R9 A second sign-in.** The review user signs in with a year-long `claude setup-token` token on the owner's
  subscription, made once and renewed yearly with `set-review-token.sh`. The docs do not say whether one person's
  token may be used by another Linux user; they describe it only as an environment variable for headless runs. A
  stolen token could spend the owner's subscription until revoked.

### Verify at rollout

- `systemd-run -p LoadCredential=` works for transient units on the box's systemd version. **Verified 29 Nov on
  systemd 252.23.** The review token is kept root-only in the runner's state folder and delivered this way.
- `runuser -u <owner> --` run from a clean root environment sets `HOME` to the owner's home. **Verified 29 Nov on
  the box (AL2023)**, so the runner's `gh` calls as the owner need no explicit `HOME`.
- A request-changes review from the reviewer account blocks the merge on `master` (standard GitHub behaviour, not yet
  checked on this repo).
- `notify-me` delivers while Claude is signed out.
- The Claude Code flag that keeps the session's credentials out of Bash children (M6, the token the session itself
  holds is visible to its tool processes): check the flag name against the installed Claude Code version.

## Alternatives considered

- **The agent approves alone** (D1). Rejected: an approval is a merge, and a prompt-injected PR could earn its own
  approval.
- **Nothing posts without the owner** (D1). Rejected: reviews would wait for the owner and lose the point of a
  runner. Reviews post alone; only the approval needs his yes.
