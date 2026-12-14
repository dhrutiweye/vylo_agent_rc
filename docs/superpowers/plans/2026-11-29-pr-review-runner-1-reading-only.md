# PR Review Runner, Plan 1: reading-only reviews end to end

> **For agentic workers:** REQUIRED SUB-SKILL: use superpowers:subagent-driven-development (recommended) or
> superpowers:executing-plans to implement this plan task by task. Steps use checkbox (`- [ ]`) syntax for tracking.
>
> **Execution (Dhrutiman, 29 Nov):** subagent-driven. Every implementer and reviewer subagent runs on **Sonnet 5.5**
> (Agent tool `model: "sonnet"`). The final whole-branch review also runs on Sonnet 5.5 unless he says otherwise.

**Goal:** Dhrutiman's agent box picks up PR review requests, runs his review skill unattended as a separate,
token-less user, and posts the review under his name. It approves only on his "approve N" in Chat. In this plan
every review is reading-only (D8): CI results, the diff, the spec and the tests, with no stack.

**Architecture:**
- A root systemd service, `claude-review-runner`, built like `claude-agent-jobs`, keeps a queue. It fills the queue
  from a 30-minute GitHub poll and from push requests the Chat bridge drops into its inbox.
- For each entry the runner:
  - prepares a run folder with Dhrutiman's tokens;
  - starts one headless `claude -p` as `dhrutiman-review` through `systemd-run`;
  - safely reads the `result.json` the run writes;
  - posts the review through `gh api` as `dhrutiman`, pinned to the reviewed commit.
- Approvals arrive the same way and go through the same pinned API.

**Tech stack:** Python 3 (stdlib only, like `agent_jobs.py`), bash, systemd, the `gh` CLI, the GitHub REST API,
the Jira REST API, and Claude Code ≥ 2.1.318.

**Spec:** `docs/superpowers/specs/2026-11-29-pr-review-agent-design.md` in voiceLog, branch
`claude/pr-review-agent-grooming-56d6cc`. Companion:
`docs/superpowers/specs/2026-11-29-pr-review-agent-decisions-and-issues.md`.

**Where to build:**
- Repo `~/Documents/code/vylo/vylo_agent_rc`, a new branch `feat/pr-review-runner` off `feat/two-way-chat`.
- Work in its own worktree, never in the checkout another session uses.
- All paths below are relative to `claude-agent-box/`.

**Plan 2** (`2026-11-29-pr-review-runner-2-stack.md`) adds the running stack on top of this plan.

## Global Constraints

- The owner is `dhrutiman` (Linux), and his GitHub login is `dhrutiweye`. The review user is `dhrutiman-review`.
  All three come from `etc/claude-code/review-runner.env`, never from code.
- Repos covered in phase 1: `WeyeTech/voiceLog`. These are never covered: `aggregator-nginx-conf`,
  `signal-x-console`, `we-gitops-k8s`.
- The pull trigger is an open, non-draft PR to `master`, not authored by `dhrutiweye`, with `dhrutiweye` requested
  **by name**. A team-only request does not count.
- The push trigger is a colleague's `request-review` through the bridge. It has priority 1, then GitHub
  requests, then re-reviews. Within each group, smaller diffs (additions + deletions) go first.
- Poll every 1800 s. Debounce a re-review for 600 s after the last push. Allow one run at a time, box-wide.
- Each run gets 3600 s of wall-clock time, and a timeout is retried once. **No daily cap.**
- An approve reply counts only within 259200 s (72 h) of the message it answers, and only for the exact head
  SHA that message named.
- The model session holds **no** GitHub, Jira or LiteLLM credential. Only the runner posts or approves.
- Every review and every approval is posted with `commit_id=<head sha>`.
- The approval body is fixed: `Approved by Dhrutiman after the agent review of <sha7>`.
- Chat copy, from spec §7.3:
  - **Clean:** `#<N> <title> by <author> — clean at <sha7> (run on stack | NOT run: <reason>). Decisions: 1) … .
    Approving merges it. Reply "approve <N>".`
  - **Blocked:** `#<N> — request changes posted at <sha7>: <blockers>. If a blocker is wrong, reply "approve <N>".`
  - **Confirm:** `#<N> has <k> blocker(s): <titles> — approve anyway? Reply "yes <N>".`
- An outbox message holds at most 3000 characters (`agent_outbox` cap). A GitHub review body holds at most
  60000 characters.
- Detect a failed sign-in or a hit usage limit from `--output-format json` fields (`is_error`, `terminal_reason`,
  `result`), **never** from the exit code. A signed-out run exits 0, as observed on the box on 29 Nov.
- `DRY_RUN=1` is the default in `review-runner.env`: nothing is posted to GitHub. The would-be review and the
  Chat message go to Dhrutiman's DM, prefixed `[dry run]`.

## Review Focus

1. **The head moves between the run's result and the post.** Post nothing, requeue the new head, and send no
   Chat message. (Task 7)
2. **`approve 749` or `yes 749` arrives with nothing pending, from a colleague, or outside a DM.** Nothing is
   approved. The owner gets "Nothing waiting for #749", and a colleague's message falls through to normal
   routing. (Tasks 6 and 8)
3. **`result.json` is missing, malformed, over 256 KB, a symlink, or names a different SHA.** Post nothing, retry
   once, then send the owner "review of #N failed: <reason>". (Task 5)
4. **A push request names a draft, closed, merged or owner-authored PR, or a repo that is not covered.** Refuse
   it and tell the requester why. Nothing is queued. (Tasks 7 and 8)
5. **The runner restarts mid-run, or after posting but before saving state.** A `running` entry is requeued, and
   a review already on GitHub at that SHA by `dhrutiweye` is never posted twice. (Tasks 1, 2 and 7)

---

> **Superseded by R12 (29 Nov):** the token lives at `/var/lib/claude-review/<owner>/review-token` (root, mode 600) and
> reaches each run through systemd `LoadCredential`, not from the review user's home. The skill is read on the box
> from `/usr/local/share/claude-agent/review/skill/...`, not from `~dhrutiman-review/.claude/`. The full report is
> copied to the owner's `~/.cache/pr-reviews/<name>-<pr>-<sha7>/`. Where the lines below say otherwise, this note wins.

### Task 0: Worktree, and a home for the skill

**Files:**
- Create: `usr/local/share/claude-agent/review/skill/voicelog-pr-review/` (a copy of
  `~/.claude/skills/voicelog-pr-review/`: `SKILL.md`, `references/`, `scripts/`)
- Create: `usr/local/share/claude-agent/review/README.md`

The skill lives in no repo today. The bundle becomes its versioned home for the box. The Mac copy stays as it
is; README.md says so and names the bundle copy as the one the box runs.

- [ ] `git -C ~/Documents/code/vylo/vylo_agent_rc worktree add ../.worktrees/vylo_agent_rc-pr-review -b feat/pr-review-runner origin/feat/two-way-chat`
- [ ] Copy the skill in. Copy the spec and both plans into `docs/superpowers/{specs,plans}/`.
- [ ] Run `./run-tests.sh`. Expected: all pass (baseline).
- [ ] Commit: `Agent box: vendor the voicelog-pr-review skill for the review runner`.

### Task 1: The queue (`review_queue.py`)

**Files:**
- Create: `usr/local/lib/claude-agent/review_queue.py`
- Test: `tests/test_review_queue.py`

**Interfaces:**
- Produces:
  - `Entry` (dataclass): `repo: str`, `pr: int`, `sha: str`, `source: str` (`"push"|"github"|"rereview"`),
    `size: int`, `requested_by: str|None`, `status: str`
    (`"queued"|"running"|"done"|"failed"|"cancelled"`), `attempts: int`, `queued_at: float`,
    `pushed_at: float`.
  - `Queue(path: str, now=time.time)`, with these methods:
    - `.offer(entry) -> str` returns `"added"|"duplicate"|"replaced"`. A new SHA for a queued or running PR
      returns `"replaced"`, and the old entry becomes `cancelled`.
    - `.next_ready(debounce_s: int) -> Entry|None`
    - `.mark(repo, pr, sha, status)`
    - `.reviewed_sha(repo, pr) -> str|None`
    - `.open_reviewed() -> list[(repo, pr, sha)]`
    - `.recover()` turns `running` back into `queued`.
  - State is JSON at the path. Writes go to a temp file followed by `os.replace`, mode 600, as in
    `agent_jobs.save_state`.

- [ ] **Write the failing tests** (unittest, `now` injected, in the style of `tests/test_jobs.py`):
  - `test_push_beats_github_beats_rereview`: three entries offered in the reverse order; `next_ready` returns the
    push entry first.
  - `test_smaller_diff_first_within_a_source`: sizes 900 and 40; the one with size 40 comes first.
  - `test_same_sha_is_duplicate`
  - `test_new_head_cancels_queued_or_running`: after `offer` of a new SHA, the old entry's status is
    `"cancelled"`.
  - `test_rereview_waits_for_debounce`: `pushed_at = now - 300`, debounce 600 → `None`. At +301 s it is returned.
  - `test_recover_requeues_running`
  - `test_state_survives_reload`
- [ ] Run `python3 -m unittest tests.test_review_queue`. Expected: FAIL (module missing).
- [ ] Implement `review_queue.py` to the interface above.
- [ ] Run the tests. Expected: PASS. Then commit.

### Task 2: GitHub calls (`review_github.py`)

**Files:**
- Create: `usr/local/lib/claude-agent/review_github.py`
- Test: `tests/test_review_github.py`

**Interfaces:**
- Produces:
  - `GitHub(run, owner_login)`. `run(argv) -> (rc, stdout)` runs the command as the owner. In production it is
    `runuser -u dhrutiman -- …`; tests pass a fake that records `argv`.
  - Methods:
    - `.requested(repo) -> list[dict]`: PRs with `number, head_sha, author, draft, base, size, title`, where the
      owner is requested by name.
    - `.pr(repo, n) -> dict`: `state, draft, base, author, head_sha, title, size`.
    - `.checks(repo, sha) -> list[dict]`: `name, state` for required checks.
    - `.has_review_at(repo, n, sha) -> bool`: a review by `owner_login` whose `commit_id == sha`.
    - `.post_review(repo, n, sha, event, body)`: `event` is `"COMMENT"|"REQUEST_CHANGES"|"APPROVE"`.
- Implementation notes:
  - Use `gh api` with `-X POST repos/{repo}/pulls/{n}/reviews -f commit_id= -f event= -F body=@<file>`. The body
    goes in a 0600 temp file, never on argv.
  - `requested()` uses `gh api 'search/issues?q=is:pr is:open draft:false review-requested:<login> repo:<repo> base:master'`,
    then `.pr()` for each result to get the head and size. Keep only PRs whose author is not the owner and whose
    base is `master`.

- [ ] **Write the failing tests:**
  - `test_post_review_pins_commit_and_never_puts_body_on_argv`: the recorded argv contains `commit_id=abc123` and
    `event=REQUEST_CHANGES`, and the body text is not in argv.
  - `test_requested_filters_drafts_own_prs_and_non_master`
  - `test_has_review_at_matches_login_and_sha`
  - `test_nonzero_rc_raises_GitHubError`
- [ ] Run. Expected: FAIL. Implement. Run. Expected: PASS. Commit.
- [ ] **Verify on GitHub** (read only), once, by hand:
  `gh api repos/WeyeTech/voiceLog/pulls/<any open PR>/reviews --jq '.[0].commit_id'` prints a SHA. That confirms
  the field exists on reviews. The REST docs list `commit_id` as an input to create-review. Record the result in
  the commit message.

### Task 3: The run folder (`review_prepare.py`)

**Files:**
- Create: `usr/local/lib/claude-agent/review_prepare.py`
- Test: `tests/test_review_prepare.py`

**Interfaces:**
- Consumes: `GitHub` from Task 2.
- Produces: `prepare(entry, gh, jira, run, root) -> str`, which returns the run directory
  `root/<repo>-<pr>-<sha7>/`. Its contents:
  - `in/pr.json` (gh pr view fields from skill §1)
  - `in/diff.patch`
  - `in/checks.json`
  - `in/jira.json`: `{key, issue, parent, frontend_subtasks: [{key, labels, assignee}]}`, or `{}` when the
    title has no VOIC key
  - `in/src/`: the `git archive <sha>` tree, with no `.git`
  - `out/`: writable by `dhrutiman-review` only
  - `in/` and the folder itself are mode 750 and owned `root:dhrutiman-review`, so the review user can read them.
- `Jira(run)` is a small client. It uses `WE_ATLASSIAN_*` from `/home/dhrutiman/.claude/wheelseye-secrets.env`,
  read by the runner. It has one method: `.context(key) -> dict` (issue → parent → children with label
  `frontend`).
- The owner's clone is `/home/dhrutiman/.cache/review-src/<repo>.git`, created with `git clone --bare` from
  `/srv/vylo/mirrors/<repo>.git` and then pointed at `github.com`. The runner refreshes it with
  `git fetch origin +refs/pull/<n>/head:refs/review/<n>`, run as `dhrutiman`.

- [ ] **Write the failing tests** (fake `run`, temp root):
  - `test_tree_is_archived_without_git_dir`: no `.git` path exists under `in/src`.
  - `test_jira_context_lists_only_frontend_siblings`
  - `test_no_voic_key_gives_empty_jira`
  - `test_out_dir_is_owned_by_review_user`: checked through the recorded `chown`/`chmod` calls.
  - `test_fetch_is_run_as_owner`: every git argv is prefixed with `runuser -u dhrutiman --`.
- [ ] Run, expect FAIL; implement; run, expect PASS; commit.

### Task 4: The headless session (`review-exec`, `review_session.py`)

**Files:**
- Create: `usr/local/bin/review-exec`. It runs **as `dhrutiman-review`**, inside the systemd-run unit.
- Create: `usr/local/lib/claude-agent/review_session.py`
- Test: `tests/test_review_session.py`

**Interfaces:**
- Produces:
  - `launch_argv(run_dir, entry, limits) -> list[str]` builds the `systemd-run --wait --collect --uid
    dhrutiman-review --gid dhrutiman-review --slice claudeagents.slice -p MemoryMax=<REVIEW_MEMORY_MAX> -p
    RuntimeMaxSec=<timeout+60> -p Nice=10 --setenv CLAUDE_AGENT_REVIEW=<repo>#<n>@<sha> --setenv
    REVIEW_RUN_DIR=<run_dir> /usr/local/bin/review-exec` command line. Copy the pattern from
    `claude-agent-jobs:54-65`.
  - `classify(rc, stdout) -> str` returns `"ok"|"signin"|"usage"|"failed"|"timeout"`.
- `review-exec`:
  - reads `CLAUDE_CODE_OAUTH_TOKEN` from `/home/dhrutiman-review/.claude/review-token` (mode 600);
  - runs `claude -p <prompt> --output-format json --max-turns <REVIEW_MAX_TURNS> --append-system-prompt
    <contents of UNATTENDED.md>` in `in/src`. The prompt is "Review PR <repo>#<n> at <sha> per the unattended
    mode. Inputs in $REVIEW_RUN_DIR/in, write $REVIEW_RUN_DIR/out/result.json";
  - prints Claude's JSON to stdout.

- [ ] **Write the failing tests:**
  - `test_signed_out_json_is_signin`: fixture `{"type":"result","subtype":"success","is_error":true,"terminal_reason":"api_error","result":"Not logged in · Please run /login"}`
    with rc 0 gives `"signin"`.
  - `test_session_limit_is_usage`: the same shape, with `result` containing "You've hit your session limit"
    (also "Request rejected (429)", "Server is temporarily limiting requests") → `"usage"`.
  - `test_token_revoked_or_expired_is_signin`: "OAuth token revoked" and "Login expired".
  - `test_rc_124_is_timeout`
  - `test_is_error_other_is_failed`
  - `test_ok`: `is_error: false` → `"ok"`.
  - `test_launch_argv_runs_as_review_user_with_env`
- [ ] Run, expect FAIL; implement; run, expect PASS.
- [ ] **Observe on the box** (read only, as `dhrutiman`, with a temporary `CLAUDE_CONFIG_DIR`): run
  `CLAUDE_CODE_OAUTH_TOKEN=invalid claude -p hi --output-format json`. Add its exact `result` text as a fixture to
  `test_token_revoked_or_expired_is_signin`, so it matches.
- [ ] Commit.

### Task 5: Reading the result, and the text it produces (`review_result.py`, `UNATTENDED.md`)

**Files:**
- Create: `usr/local/lib/claude-agent/review_result.py`
- Create: `usr/local/share/claude-agent/review/UNATTENDED.md` and `…/review/result.schema.json`
- Test: `tests/test_review_result.py`

**Interfaces:**
- `result.json` schema (pinned in `result.schema.json`, and described in `UNATTENDED.md`):
  `{sha, verdict: "clean"|"blocked", ran_on_stack: bool, not_run_reason: str|null,
  blockers: [{title ≤120, detail}], decisions: [{title ≤120, question}], suggestions: [str],
  contract: {breaking: [str], additive: [str], frontend_owner: str|null}, review_body: str, report_path: str}`.
  `verdict == "blocked"` exactly when `blockers` is non-empty.
- Produces:
  - `load(run_dir, uid) -> Result`, which raises `BadResult(reason)`. It reads through
    `agent_outbox.open_user_dir`/`read_user_file`, with no symlinks and a cap of 262144 bytes.
  - `review_body(result) -> str`, capped at 60000 characters. When cut, it ends with
    `… (truncated, full report on the box)`.
  - `chat_text(entry, pr, result, dry_run) -> str`, at most 3000 characters, with the exact Global Constraints
    copy. When it is too long, it keeps the first line and the reply line, cuts decisions to titles, then blockers
    to titles, then adds `+<k> more`.
- `UNATTENDED.md` holds the spec §6 rules:
  - the three changed stops;
  - spec review, test review and contract classification (additive vs breaking, the D3 list);
  - the blocker list (spec §7.1);
  - that decisions are questions to the author;
  - that it may never post, push or comment;
  - that in Plan 1 it is always `ran_on_stack: false` with `not_run_reason: "stack not enabled yet"`;
  - that it writes only `out/result.json` and `out/report.md`.

- [ ] **Write the failing tests:**
  - `test_symlink_is_refused`, `test_oversized_is_refused`, `test_wrong_sha_is_refused`
  - `test_blocked_without_blockers_is_refused`
  - `test_chat_text_fits_3000_and_keeps_reply_line`: 40 long decisions.
  - `test_chat_text_clean_copy_exact` and `test_chat_text_blocked_copy_exact`
  - `test_review_body_truncates_at_60000`
  - `test_unattended_md_names_result_path_and_schema_fields`: every top-level schema key appears in
    UNATTENDED.md.
- [ ] Run, expect FAIL; implement; run, expect PASS; commit.

### Task 6: Approvals (`review_approve.py`)

**Files:**
- Create: `usr/local/lib/claude-agent/review_approve.py`
- Test: `tests/test_review_approve.py`

**Interfaces:**
- Consumes: `GitHub.pr`, `GitHub.post_review` (Task 2), and the `Queue` (Task 1).
- Produces:
  - `Offers(path, now)` records what Dhrutiman was offered: `{(repo, pr): {sha, blockers: [titles], offered_at,
    confirm_pending: bool}}`.
  - Its methods:
    - `.offer(repo, pr, sha, blockers)`
    - `.handle(command: str, gh) -> str`. `command` is `"approve <N>"`, `"approve <repo>#<N>"` or `"yes <N>"`.
      It returns the reply text, and calls `gh.post_review(..., "APPROVE", fixed body)` only when every check
      passes.
- Rules:
  - The PR must be open, and its head must equal the offered SHA. Otherwise reply `#<N> moved to <sha7>,
    re-reviewing` and requeue it.
  - The offer must be at most 72 h old.
  - If there are blockers, an `approve` sets `confirm_pending` and returns the Confirm copy. A later `yes <N>`
    approves.
  - `yes <N>` with no pending confirmation returns `Nothing waiting for #<N>`.
  - With `<N>` alone, look it up across covered repos; if more than one matches, ask for `<repo>#<N>`.

- [ ] **Write the failing tests:**
  - `test_clean_offer_approves_pinned_sha_with_fixed_body`
  - `test_head_moved_refuses_and_requeues`
  - `test_older_than_72h_refuses`
  - `test_blocked_needs_yes_n_and_yes_alone_does_nothing`
  - `test_yes_without_pending_says_nothing_waiting`
  - `test_closed_pr_refuses`
  - `test_dry_run_never_calls_post_review`
- [ ] Run, expect FAIL; implement; run, expect PASS; commit.

### Task 7: The runner (`review_runner.py`, `claude-review-runner`)

**Files:**
- Create: `usr/local/lib/claude-agent/review_runner.py`, `usr/local/bin/claude-review-runner`
- Create: `etc/systemd/system/claude-review-runner.service` (root, `Type=simple`, `Restart=on-failure`, like
  `claude-agent-jobs.service`)
- Create: `etc/claude-code/review-runner.env`. Its keys: `REVIEW_OWNER`, `REVIEW_GH_LOGIN`, `REVIEW_USER`,
  `REVIEW_REPOS`, `REVIEW_POLL_SECONDS=1800`, `REVIEW_DEBOUNCE_SECONDS=600`,
  `REVIEW_RUN_TIMEOUT_SECONDS=3600`, `REVIEW_MAX_TURNS=200`, `REVIEW_MEMORY_MAX=2G`,
  `REVIEW_CI_WAIT_SECONDS=1800`, `REVIEW_APPROVE_WINDOW_SECONDS=259200`, `REVIEW_DRY_RUN=1`.
- Test: `tests/test_review_runner.py`

**Interfaces:**
- Consumes: everything from Tasks 1–6.
- Produces: `Runner(host, cfg, now)` with `.tick()`.
- `host` provides:
  - `gh`, `jira`, `notify(text)` (through `agent_outbox.write` into the owner's home);
  - `launch(argv) -> handle.poll()`;
  - `read_inbox() -> list[dict]`, which reads `/var/lib/claude-review/<owner>/inbox/*.json` written by the bridge
    (Task 8);
  - `token_ok() -> bool` for the GitHub and Jira checks.
- `tick()`, in order:
  1. Drain the inbox:
     - `{"kind":"approve","text"}` → `Offers.handle`, then notify with the reply.
     - `{"kind":"review","repo","pr","from"}` → validate with `gh.pr`, then `Queue.offer(source="push")`.
       Reply with `host.notify_person(from, text)`, which is `agent_outbox.write` into the requester's home, either
       with the queue position or with why it was refused (draft, closed, merged, owner's own, not covered).
     - Keep `from` on the entry, and send them the posted review's link once it is up.
  2. Every `POLL_SECONDS`:
     - `gh.requested()` for each repo → `offer(source="github")`;
     - `open_reviewed()`, where the head changed → `offer(source="rereview", pushed_at=…)`.
  3. While paused (`signin`, `usage`, or a failed token check), retry the check each tick and notify once per
     pause.
  4. If nothing is running, take `next_ready`. Wait while a required check is pending, for up to
     `CI_WAIT_SECONDS`. Then `prepare` → `launch`.
  5. When a run ends: `classify`.
     - `ok`: `load` → re-read the head. If it moved: requeue, post nothing. If `has_review_at`: skip the post.
       Otherwise `post_review` (REQUEST_CHANGES when blocked, else COMMENT).
     - After that, `Offers.offer` and notify `chat_text`.
     - `signin` or `usage`: pause and requeue.
     - `failed` or `timeout`: retry once, then notify the failure.
  6. On start: `Queue.recover()`.

- [ ] **Write the failing tests** (a FakeHost like `test_jobs.py`'s, with a clock):
  - `test_head_moved_after_run_posts_nothing_and_requeues` (Review Focus 1)
  - `test_existing_review_at_sha_is_not_posted_again` (Review Focus 5)
  - `test_restart_requeues_running` (Review Focus 5)
  - `test_blocked_posts_request_changes_and_blocked_copy`
  - `test_clean_posts_comment_and_offers_approval`
  - `test_signin_pauses_queue_and_notifies_once`
  - `test_push_request_for_draft_closed_own_or_uncovered_is_refused_with_reason` (Review Focus 4)
  - `test_bad_result_retried_once_then_reported` (Review Focus 3)
  - `test_dry_run_posts_nothing_and_prefixes_chat`
  - `test_one_run_at_a_time`
- [ ] Run, expect FAIL; implement; run, expect PASS; commit.

### Task 8: Chat bridge and `request-review`

**Files:**
- Modify:
  - `usr/local/lib/claude-agent/chat_bridge.py`:
    - in `handle_event`, an `elif` before `_route` (:538), next to `jobs` at :532;
    - in `check_outbox` (:1909–1914), a new branch for kind `review`.
  - `usr/local/lib/claude-agent/agent_outbox.py`:
    - `take()` (:320–340) also passes `kind:"review"`;
    - add `write_review(home, to, repo, pr)`.
- Create: `usr/local/bin/request-review` (`request-review NAME <PR URL or repo#N>`, the counterpart of
  `ask-colleague`).
- Test: extend `tests/test_chat_bridge.py`, and add `tests/test_request_review.py`.

**Interfaces:**
- Produces:
  - `Bridge._on_review_command(person, space, text) -> bool`. It matches
    `^(approve|yes)\s+([\w.-]+/[\w.-]+#)?\d+$` (case-insensitive) **only** when `person["linux_user"] ==
    REVIEW_OWNER` and the space is that person's DM. It writes `{"kind":"approve","text"}` to the runner inbox
    and replies `Got it, checking #<N>…`. It returns False otherwise, so the message routes as before.
  - `Bridge._on_outbox_review(person, msg)`. The target must be the review owner and the PR must parse.
    It writes `{"kind":"review","repo","pr","from": person name}` to the runner inbox. The colleague's own
    approval of the send works as it does for `ask` (the `_on_outbox_ask` pattern).

- [ ] **Write the failing tests:**
  - `test_owner_approve_749_goes_to_runner_inbox_not_route`
  - `test_colleague_typing_approve_749_routes_normally` (Review Focus 2)
  - `test_owner_yes_749_goes_to_runner_inbox`, while a bare `yes` still reaches `_candidates` as before
  - `test_review_outbox_kind_is_taken_and_reaches_runner_inbox`
  - `test_review_request_to_non_owner_is_refused`
  - `test_request_review_cli_writes_outbox_kind_review`
- [ ] Run the whole bridge suite, expect FAIL on the new tests; implement; run, expect all PASS; commit.

### Task 9: Guard review mode

**Files:**
- Modify: `usr/local/bin/claude-guard.sh`. Add a `CLAUDE_AGENT_REVIEW` case beside `CLAUDE_AGENT_JOB` (:98).
- Test: `tests/test_guard.sh`

When `CLAUDE_AGENT_REVIEW` is set, deny with the reason "Review runs never post; write out/result.json":
- `gh pr review`, `gh pr comment`, `gh pr edit`, `gh pr checkout`;
- `gh issue comment`;
- any `gh api` write;
- `git push`, `git commit`;
- writes to Jira or Confluence through MCP.

Everything else keeps today's rules.

- [ ] **Write the failing cases** in the existing `t` style, with `CLAUDE_AGENT_REVIEW=WeyeTech/voiceLog#1@abc`:
  - deny `gh pr review 1 --comment -b x`, `gh pr comment 1 -b x`, `git push origin x`,
    `gh api -X POST repos/a/b/issues/1/comments`
  - allow `gh pr view 1`, `git diff`
  - without the variable: allow `gh pr review 12 --comment -b ok` (unchanged)
- [ ] Run `./run-tests.sh`, expect FAIL; implement; run, expect PASS; commit.

### Task 10: Install, users, token, docs

**Files:**
- Create:
  - `usr/local/bin/add-review-user.sh <owner>`: `useradd -m dhrutiman-review`, locked, home 700, added to the
    `docker` group only in Plan 2. Writes `/var/lib/claude-review/<owner>/{inbox,runs}` (root 711) and installs
    the skill copy plus `UNATTENDED.md` into `~dhrutiman-review/.claude/`.
  - `usr/local/bin/set-review-token.sh <owner>`: reads the `claude setup-token` value from a hidden prompt or
    `--token-file`, checks it with `claude -p ok --output-format json`, then stores it as
    `/home/<owner>-review/.claude/review-token` (600).
- Modify: `install-box.sh` (add the new bins, libs, unit, env and share files to its lists),
  `tests/test_install_files.sh`, `etc/claude-code/CLAUDE.md` (a `request-review` section next to `ask-colleague`).
- Create: `docs/adr/ADR-AGENTBOX-0001-review-runner-approves-on-owner-yes.md`, `status: proposed`. It records the
  standing-rule change: "an agent never approves; the review runner approves one commit on its owner's Chat yes".

- [ ] Extend `test_install_files.sh` so every new file is listed and installed with the right mode. Run, expect
  FAIL; implement; run, expect PASS.
- [ ] Commit.

### Task 11: First deploy, dry run (on the box; needs Dhrutiman)

- [ ] Deploy the branch with `install-box.sh`. Then run `add-review-user.sh dhrutiman`, then
  `systemctl enable --now claude-review-runner`. `REVIEW_DRY_RUN=1` stays on.
- [ ] **Dhrutiman:** run `claude setup-token` once, then `sudo set-review-token.sh dhrutiman`.
- [ ] Verify that `notify-me` delivers while the review token is invalid: set a bad token and check his DM for the
  pause message.
- [ ] Ask Shivarpit's agent (or one of Dhrutiman's other agents) to `request-review dhrutiman WeyeTech/voiceLog#<open PR>`.
  Expected: within one tick, the `[dry run]` review and Chat message reach his DM, and nothing appears on GitHub.
- [ ] Wait one poll for a PR naming `dhrutiweye`. Expected: a dry-run message for it.
- [ ] Verify that request-changes blocks a merge on master. Read the PR page's merge box on a PR where
  `dhrutiweye` already requested changes, or confirm with Dhrutiman. Record the result in the ADR.
- [ ] **Dhrutiman decides** whether to set `REVIEW_DRY_RUN=0`. Only on his yes in chat:
  `systemctl restart claude-review-runner`.
