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

Disk clean-up rides on `down-all`. It keeps what every review reuses and removes what one review built:

- **Kept:** base images (Mongo, Kafka, Postgres, Redis, Maven, Python) and the `prreview-m2` Maven cache. Nothing automatic removes them.
- **Removed:** the review's `prreview-voicelog-*` and `prreview-vylo-chat:*` images, and untagged images that carry the `claude-review.build=1` label (every image the review builds has it). Images without the label are never touched.
- **Capped, not cleared:** the Docker build cache is cut back to 3 GB (`PR_STACK_CACHE_KEEP_GB`), least recently used first, so the dependency layers every build reuses stay and one PR's own layers go. When a run is held back by the **disk** gate, the runner's one teardown is `down-all --deep`, which caps it at 1 GB (`PR_STACK_CACHE_KEEP_DEEP_GB`). If disk is still short after that, the runner removes every Docker image no container uses (`docker image prune -a -f`), once per wait and never during a run; whoever needs one pulls or builds it again. The Maven cache volumes are never touched. The build cache and images are the Docker daemon's, so both also apply to anyone else on the box.

To turn the stack off again: set `REVIEW_STACK=0` in `/etc/claude-code/review-runner.env`, run `sudo add-review-user.sh dhrutiman` again (it now removes `dhrutiman-review` from the `docker` group) and restart `claude-review-runner`.

Teardown covers only the `prreview` compose project and the named `prreview` objects (network, baseline container, `prreview-voicelog-*` images). A container a session starts some other way (a plain `docker run -d`, another compose project) survives it; that is inherent to R1b.

The Maven cache volume `prreview-m2` is shared by all PRs and is never removed by teardown. A PR could plant artefacts in it that a later PR's build uses (within R1b: the session already has Docker). Prune it by hand if it grows: `docker volume rm prreview-m2`.

Risk R1b: docker is root-equivalent on this box, and the review user can now use it (accepted 29 Nov).

## Other repos and your own PRs

- Add a repo to `REVIEW_REPOS` (comma separated) to review it, then restart `claude-review-runner` and
  `claude-agent-bridge` (the bot checks the list too). Only `REVIEW_STACK_REPOS` (voiceLog; AudioVerse once turned on, below) gets the test stack;
  any other repo is reviewed by reading, its report says "no test stack for <repo>", and it never waits on the
  memory gate.
- You may send "review <link>" for your own PR, a draft included. GitHub lets nobody approve or request changes on
  their own PR, so it is posted as a comment and nothing is offered to approve. Colleagues still cannot queue your
  PRs, and the poll never re-reviews them on its own (a push during the review you asked for is still reviewed).
- **A push never starts a review on its own.** The poll queues a PR only while you are a requested reviewer on
  GitHub: the author's first request, or their "Re-request review" after fixing (GitHub drops the request once a
  review is posted). So a string of fix-up commits gets one review, when the author asks. A head already reviewed is
  never run again. Two cases still follow a moving head, because the review was asked for and nothing was posted:
  the head moved while the review ran, or before you replied "approve".
- **Only a request that names you counts.** A request to a team you are in does not: CODEOWNERS asks the
  Vylo_reviewer team on every PR, so counting it would review every PR. The poll searches
  `user-review-requested:`, not `review-requested:`. If the team ever turns on GitHub's automatic reviewer
  assignment, GitHub turns the team request into one naming people, and that will count.

## AudioVerse runs

An AudioVerse PR is reviewed with its tests run (`av-test.sh`, Level 1, every changed `apps/*`, no keys). A PR that changes `apps/vylo_chat` also gets the chat API run against a real model (`av-chat.sh`, Level 2) on the voiceLog **master** stack.

- The model key is the staging gateway key in `<REVIEW_STATE_DIR>/<owner>/staging-litellm-key` (root, mode 600), or the file `REVIEW_LLM_KEY_FILE` names. Only the runner reads it. It reaches the proxy container read-only; the review session and the PR's containers get a dummy key.
- Calls go through `prreview-llm-proxy`, which renames prod's `claude-*` models to the staging gateway's names. Some are **stand-ins** (Haiku 5.5 runs as Haiku 4.5, Sonnet 5.5 as Sonnet 5, Opus 5.5 as Opus 4.8), and every report says its numbers are not prod's. Each run is capped (400 calls, 3,000,000 tokens).
- `$run_dir/llm/usage.jsonl` has one line per call; `av-chat.sh usage` sums it. A run like #333 cost about $0.06.
- `ai_work_flow`, `scheduler` and `eval_harness` are tests only: they need S3 and LangSmith for a live run.

### Going live with AudioVerse

Do these in order; the first run is a dry run.

1. Put the staging gateway key on the box: `sudo set-review-llm-key.sh <owner>`. It asks for the key at a hidden prompt (or takes `--key-file <path>`), writes `/var/lib/claude-review/<owner>/staging-litellm-key` (root, mode 600) and checks it against the gateway with one tiny call.
2. In `/etc/claude-code/review-runner.env` set `REVIEW_STACK=1`, `REVIEW_REPOS=WeyeTech/voiceLog,WeyeTech/AudioVerse` and `REVIEW_STACK_REPOS=WeyeTech/voiceLog,WeyeTech/AudioVerse`. Both lists, not one. The `REVIEW_LLM_*` keys keep their defaults (`REVIEW_LLM_REPOS=WeyeTech/AudioVerse`, upstream `https://litellm.staging-we.com`, 400 requests and 3,000,000 tokens per run).
3. `sudo add-review-user.sh <owner>` if the review user is not yet in the `docker` group, then `sudo systemctl restart claude-review-runner` (and `claude-agent-bridge` for the repo list).
4. Leave `REVIEW_DRY_RUN=1` for the first AudioVerse PR and read what would be posted before setting it to `0`.

Things to know:

- **Stand-ins.** Some models run as an older one (Haiku 5.5 as Haiku 4.5, Sonnet 5.5 as Sonnet 5, Opus 5.5 as Opus 4.8). The review names them and never treats a stand-in number as a blocker.
- **Cost.** About $0.02 to $0.06 of model calls per Level 2 run, plus about $2.7 for the review session itself (measured).
- **The key is readable by the docker group.** Anyone in the `docker` group (the review user included) can read the key from the proxy container. Accepted risk R1b; it is a staging key with a per-run ceiling.
