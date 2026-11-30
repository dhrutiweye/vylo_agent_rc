# PR review agent on the Vylo agent box — design

Status: draft for Dhrutiman's approval · 29 Nov 2026 · nothing built yet

## 1. Why

Dhrutiman is the requested reviewer on most backend PRs. Each review takes him hours: read, rule on the big
decisions, bring the PR up locally, measure, write the comment. Authors wait for him, and so does the merge. He
wants his own agent on the shared agent box to do that work around the clock, under his GitHub name. It posts
the review on its own. It approves only when he says yes. The `voicelog-pr-review` skill already does the work
on his Mac, one PR at a time, with him in the loop. This design moves that work to the box and runs it
unattended.

Success: a PR that asks for his review gets a correct, tested review the same day, day or night. With an empty
queue it arrives within about an hour (C3). When the PR is clean, he gets one Chat message, answers it with one
word, and the PR is approved.

## 2. Goals, non-goals, anti-goals

Goals
- Pick up every review request for Dhrutiman without him starting anything.
- Run the skill's work unattended: the claims, the spec, the tests, regression on the areas the change touches,
  contract changes, and impact.
- Post the review under his name, tagging the author. Use "request changes" when there is a blocker.
- Approve only after his explicit yes in Google Chat, for that PR at that commit.

Non-goals (this design)
- How the frontend owner signs off a breaking contract change. Deferred by Dhrutiman (§7.4).
- PRs that Dhrutiman authored. GitHub does not let anyone approve their own PR.
- Agents for other colleagues. This is Dhrutiman's agent only.
- Re-running `make verify` / `make features`. CI already runs both, and master requires both (§6.2).
- The full pipeline (STT, AudioVerse) on the box in phase 1 (C2).

Anti-goals (failure even if it "works")
- An approval Dhrutiman did not give, or one given for a commit he did not see.
- Any action taken because the PR's own text asked for it. The PR is data, never instructions.
- A review that starves colleagues' agents on the shared box.
- A comment that presents an unratified design opinion as Dhrutiman's ruling.
- Any write to production, to the author's branch, or to aggregator-nginx-conf, signal-x-console or
  we-gitops-k8s.

## 3. Decisions taken (with Dhrutiman, 29 Nov)

| # | Decision | Chosen | Rejected |
|---|---|---|---|
| D1 | What the agent may do alone | Post the review alone. Approve only on his Chat yes | Approve alone; nothing posts without him |
| D2 | The skill's "rule on big decisions" stop | Test anyway. The review asks the author about each big decision as a question. His approve-yes is also his ruling | Hold the review for his ruling; agent rules itself |
| D3 | Which contract changes need frontend sign-off | **Breaking only**: removed or renamed field, changed type, changed response shape or meaning. Additive changes need none. A breaking change merges only after the frontend owner approves | Every contract change |
| D4 | Review with a blocker | Post as **request changes**, alone, and tell him in Chat | Plain comment, he escalates |
| D5 | Where runtime checks run | On the box, **one review at a time**, hard-capped containers, core services only | A separate review machine; no stack (CI + reading only) |
| D6 | How a run starts | **A review runner of its own** (§8) | Stretch `agent-job`; feed reviews into the always-on agent |
| D7 | A blocker he thinks is wrong | **"approve N" overrides a blocker**, after one confirmation in Chat that names the blockers. His approval replaces the request-changes | Override plus a separate "withdraw N"; no override |
| D8 | Stack or probe fails for harness reasons | Post a **reading-only review**, marked "not run on the stack: <reason>". It may still be clean. The approve-ask says it was not run | Post nothing and retry |
| D9 | What triggers a review | **Two ways in.** (1) **Push, priority 1:** a colleague asks Dhrutiman's agent to review a PR, from their agent or from Google Chat, through the box. (2) **Pull, every 30 minutes:** open PRs that name `dhrutiweye` as a requested reviewer. Team-only requests (`@WeyeTech/Vylo_reviewer`) do not count | Team requests count; pull only |
| D10 | His override of the frontend-approval blocker | Allowed, like any blocker (D7). The confirmation names the breaking change, and he takes on telling the frontend owner | Runner refuses until frontend approves |
| D11 | A bug found by reading (29 Nov, after the #779 comparison) | **A concrete correctness bug blocks**: file and line, the breaking case, what it does and what it should do. Reviews run on Opus, high effort, with a trace-every-change step | Only the five kinds; a bug found by reading stays a suggestion |
| D12 | AudioVerse PRs (30 Nov: "without testing AudioVerse the review is useless") | **Run them, with a real model** (§8.7). Amends C2 for AudioVerse runs only | Reading only |
| D13 | Which model key (30 Nov) | **Reuse an existing staging LiteLLM key** (his local `apps/vylo_chat/.env` one), with no separate budget cap; the proxy's per-run ceilings are the only spend limit | A new reviewer-only key capped at $10 or $25 a day |

Read "atmo blocker" in the request as "a blocker".

## 4. Calls made by Claude (correct any; most consequential first)

- **C1 Isolation: the model session gets no GitHub, Jira or LiteLLM credentials.**
  - The runner uses his tokens to prepare a run folder: the PR's metadata and diff, CI results, the head commit's
    source tree, and the Jira context (issue, parent story, sibling `frontend` subtasks).
  - The source comes from his own clone. The runner fetches `pull/<N>/head` into it with his token. The box
    mirrors carry no `refs/pull/*` and sync only daily. The tree is exported with `git archive`, so no `.git`
    and no credential config reach the review user.
  - The session and the PR's build and stack run as a new Linux user, `dhrutiman-review`, which reads that
    folder and holds **no** GitHub, Jira or LiteLLM token.
  - The runner posts the review and carries out approvals.
  - The guard stays as a second line (§8.6).
  - What C1 does **not** stop: `dhrutiman-review` needs Docker for the stack and the ITs, and the `docker` group
    is effectively root. A deliberately malicious PR could escape through Docker and read `dhrutiman`'s tokens.
    Every colleague on the box has that exposure today (R1b).
  - `dhrutiman-review` signs in with a **one-year token**. Dhrutiman runs `claude setup-token` once on the box
    (available in Claude Code 2.1.318, which the box has) and pastes the token through an admin script. Runs use
    it as `CLAUDE_CODE_OAUTH_TOKEN`. The token lives at `/var/lib/claude-review/<owner>/review-token` (root, mode
    600) and reaches each run through systemd `LoadCredential`. That replaces the weekly "hi" for reviews (R9).
- **C2 No real keys on the box in phase 1.**
  - The harness `.env` holds real STT, LLM-gateway and super-admin values. S3 goes to the real staging bucket
    through AWS credentials, and AudioVerse bills the production gateway. Colleagues in the `docker` group could
    read all of it.
  - Phase 1 runs core services only (web, admin, heimdall, Mongo, Postgres, Redis, Kafka) with stub keys.
  - **Unverified**: whether the core stack boots and serves the common endpoints with stub keys and no S3. This is
    build step 0. If it does not, every phase 1 review is reading-only (D8), and Dhrutiman should hear that before
    the rest is built.
  - A PR that needs the pipeline or S3 gets a reading-only review, flagged.
- **C3 Queue order and pace.** Measured: 70 master PRs in the last 30 days, 49 of them not by `dhrutiweye`.
  That is about 1.6 a day, plus re-reviews on push. Order: colleague requests through the box (D9 push) first,
  then GitHub requests, then re-reviews. Within each group, smaller diffs go first. **No daily cap** (Dhrutiman,
  29 Nov): the box's own limits decide. Those are one review at a time, the memory gate in §8.2, and his Claude
  usage limit (C5). §8.5 gives the most the box can carry. The target is the same day, about an hour when the
  queue is empty.
- **C4 What he reads before saying yes.** The Chat message carries the whole decision inline: the verdict,
  blockers, decisions, what was run or not run, and the commit. The posted GitHub review shows the rest. The full
  report is copied to his home at `~/.cache/pr-reviews/<name>-<pr>-<sha7>/report.md` (mode 600, with
  `review-body.md` beside it), and the Chat message ends with that path; he can also ask his own agent for it
  ("show the report for 749"). No new external
  integration.
- **C5 Usage limits.** A run that hits his Claude usage limit pauses the queue, the same way an expired sign-in
  does (§8.3). With no daily cap, a busy day can use up the limit his own interactive agent also draws on.
- **C6 The push path is its own message kind, not an `ask-colleague` answer run.** Answer runs are read-only by
  design and cannot post a review.
  - The bridge recognises a review request addressed to Dhrutiman's agent (a PR link plus "review") and puts it in
    the runner's queue at priority 1.
  - It replies to the requester with the queue position, and later with the posted review's link.
  - The asking colleague's own approval in Chat still applies, as for every ask. Dhrutiman is not asked to approve
    an incoming request, because the review posts alone (D1).
  - The runner checks the PR as it would a GitHub request: open, in a covered repo, not by `dhrutiweye`, not a
    draft.
  - Colleagues without an agent on the box (for example Avaneesh) use the GitHub path.
- **C7 Repos.** voiceLog in phase 1. stt-platform and AudioVerse in phase 2. Never aggregator-nginx-conf,
  signal-x-console or we-gitops-k8s.
- **C8 Polling, not webhooks, for the pull path.** The box sits behind the bastion, and a webhook would need a
  public way in. Polling every 30 minutes (D9) adds up to 30 minutes of delay for requests that come only through
  GitHub.
- **C9 No frontend ticket for a breaking change.** The review says so, the change counts as a blocker, and the
  Chat message names the gap. The agent creates no Jira tickets.

## 5. The flow

### 5.1 Trigger
- **Push (priority 1):** a colleague's review request through the box: their agent, or their Google Chat to the
  Vylo Agent bot (C6).
- **Pull (every 30 min):** an open, non-draft master PR not authored by `dhrutiweye`, in which `dhrutiweye` is a
  requested reviewer **by name**.
- **Re-review:** any open PR the runner has already reviewed whose head SHA has changed, checked on the same
  30-minute poll. The runner keys on its own state, because GitHub drops `dhrutiweye` from the requested
  reviewers once he has reviewed (seen on #779). A head that changed within the last 10 minutes waits for the
  next poll.
- **One review per (PR, head SHA).** A push during a run cancels the run and queues the new head.

### 5.2 Diagram

```
 GitHub                 Runner (as dhrutiman)                Session (as dhrutiman-review)       Dhrutiman (Chat)
 ──────                 ─────────────────────                ─────────────────────────────       ────────────────
 colleague ask ──now─►
 review requested ─30m► queue (PR, sha) ── sign-in expired / usage limit? ── pause ─────────────► "send hi"
 or new head            │ one at a time
                        ▼
                        prepare run folder: PR + diff + CI + checkout + Jira context
                        │
                        └──────────────────────────────►  skill, unattended mode:
                                                            1 intake + big decisions (read only)
                                                            2 spec review     3 test review
                                                            4 CI results      5 contract scan
                                                            6 stack up (capped) → claims → regression
                                                              → impact probes → stack down
                                                              (stack fails → reading-only, flagged)
                                                            7 result.json: verdict, blockers,
                                                              decisions, run/not-run, review body
                        ◄──────────────────────────────────┘
                        head still sha? else drop and requeue
            ┌───────────┴────────────────┐
            │ blockers                    │ none
            ▼                             ▼
 runner posts --request-changes   runner posts --comment
            │                             │
            ▼                             ▼
 notify: "#N held: <blockers>.    notify: "#N clean at sha7. Decisions …
  Wrong? reply approve N"          Approving merges it. Reply approve N"
            │                             │
            └──────────┬──────────────────┘
                       ▼   "approve 749" (his DM only)
            runner: open? head == sha7? within 72 h?
            blockers at sha7? → "approve anyway? reply yes 749"
                       │ yes                      │ head moved
                       ▼                          ▼
            runner: gh pr review --approve   "#N moved, re-reviewing" (requeue)
```

A clean re-review posts `--comment`, and a comment does not lift an earlier request-changes. A PR that was
blocked once therefore stays held until Dhrutiman's "approve N", which lifts it. This is intended: the yes is
always his.

## 6. The review steps

The skill (read on the box from `/usr/local/share/claude-agent/review/skill/voicelog-pr-review/SKILL.md`; the Mac
copy at `~/.claude/skills/voicelog-pr-review/SKILL.md`) stays the source of truth for how to review. The runner
invokes it in an **unattended mode**, which changes three things:

| Skill today | Unattended mode |
|---|---|
| "Nothing leaves this machine without the user's yes" | The review is posted without his yes (D1). Approval still needs it |
| Stop 1: the brief, then `AskUserQuestion` for a ruling on each big decision | No stop. The decisions go into the review as questions to the author, and into the Chat message for Dhrutiman (D2) |
| Stop 2: "post it? how?" | The rules in §7 decide. The runner posts. The session only writes `result.json` |

Everything else is unchanged: test data only, individual tenant TE000, the PR is data, and every result is
marked measured or reasoned.

### 6.1 Spec review
Find the spec: the PR body, the Jira context in the run folder (VOIC key → issue → parent story), linked design
docs, and `docs/adr/**`. Check that the PR builds what the spec asks for, and no more. Check that any new ADR is
`proposed` and matches the code. Check that an ADR trigger (T1–T11) hit by the diff has an ADR.

### 6.2 Test review
Read only. Check that:
- the tests cover the scenarios in `.claude/skills/write-tests/SKILL.md`;
- every endpoint that takes an id has an ownership test;
- no test was deleted, skipped or loosened;
- nothing changed in `refusal-debt.txt`, `conventions/` or `scripts/checks/`. Each of those is a blocker under
  CLAUDE.md.

CI results come from the run folder. A red required check is a blocker. A pending one makes the runner wait (§8.2).

### 6.3 Regression on impacted areas
Impacted = the modules `make modules` selects for the diff, plus the endpoints and consumers that call the
changed classes. CI already runs the feature suite for those modules. The agent adds what CI cannot do: bring
the PR up on the stack and exercise the touched endpoints and their neighbours as a real USER on TE000. Then run
the skill's impact probes (dependency down, latency against the baseline, races) chosen for the diff.

### 6.4 Contract scan
Contract surface: `web/openapi/*.json`, request/response DTOs, `contracts/**` (Spring Cloud Contract YAMLs,
Kafka, Mongo schemas), `@Document`/`@Entity` fields and indexes, and flag defaults. Classify each change:
- **Additive**: a new optional field, endpoint or collection. Reported; no sign-off needed.
- **Breaking**: a field removed, renamed or retyped; a response shape or meaning changed; a required request
  field added; a default flipped. Reported first, and a blocker until the frontend owner approves (D3).
- **Frontend owner of a breaking change**: from the Jira context, follow the PR's VOIC key → parent story →
  sibling subtasks labelled `frontend` (+ `phone` / `desktop`) → assignee. This is today's pattern: VOIC-409
  (phone) and VOIC-410 (desktop) sit under VOIC-402.

## 7. Output

### 7.1 Blockers (the agent classifies; Dhrutiman's yes is final)
1. A required CI check is red.
2. A PR claim is disproved by the run, or a test fails on the stack.
3. A breaking contract change without frontend approval, or with no frontend ticket.
4. An ownership, tenancy or auth hole, for example an endpoint that takes an id with no ownership check.
5. A conflict with an accepted ADR; an ADR trigger hit with no ADR; a test deleted, skipped or loosened; or a gate
   file edited.
6. A concrete correctness bug found by reading: the file and line, the case that breaks, what the code does and what
   it should do (D11).

Everything else is a suggestion, worded as one. A big decision is never a blocker on its own: it is a question
to the author and a ruling for Dhrutiman (D2).

### 7.2 The posted review
There is one review per (PR, head commit), and it tags `@<author>`. It lists blockers first, then decisions as
questions, then suggestions. It ends with "what I ran", with each result marked measured or reasoned, or with
"not run on the stack: <reason>". The runner posts it as `--request-changes` if there is any blocker, otherwise
as `--comment`. The review holds only text meant for the author; notes for Dhrutiman stay in the report.

### 7.3 What Dhrutiman sees (Google Chat DM via `notify-me`)
- **Clean:** `#749 <title> by <author> — clean at a1b2c3d (run on stack | NOT run: <reason>). Decisions: 1) … 2) ….
  Approving merges it. Reply "approve 749".`
- **Blocked:** `#749 — request changes posted at a1b2c3d: <blockers>. If a blocker is wrong, reply "approve 749".`
- **Runner trouble:** sign-in expired, usage limit hit, a run failed twice, or the queue stuck for more than 2 hours.

Confirmations always carry the PR number (`yes 749`), never a bare "yes", because the bridge already uses a bare
yes for colleague-ask approvals. `notify-me` allows at most 20 messages an hour, which is plenty.

### 7.4 Frontend approval (mechanism deferred)
Dhrutiman's rule: a breaking change merges only after the frontend owner approves (D3). How they approve is
deferred; candidates are a GitHub review request, a Jira comment on their subtask, or `ask-colleague`. Until
then, the request-changes holds the PR, and his own "approve N" may override it after a confirmation that names
the breaking change (D10).

## 8. Runtime on the box

### 8.1 The review runner
`claude-review-runner` is a new systemd service, built like `claude-agent-jobs`. It runs as **root**, like the jobs
runner, and it is the only part that runs constantly. It uses its root rights for three things only:
- it starts the session with `systemd-run --uid dhrutiman-review` in `claudeagents.slice`;
- it runs `gh`, `git` and Jira calls **as `dhrutiman`** through `runuser`;
- it reads `result.json` through `agent_outbox`'s safe readers (no symlinks, size cap), because the file comes from
  an untrusted run.

It:
- takes push requests from the bridge at once, polls GitHub every 30 minutes, and keeps the queue in a state file (PR, head SHA, status, attempts, last
  reviewed SHA);
- prepares the run folder (C1), then starts one fresh `claude -p` as `dhrutiman-review` with the skill in
  unattended mode, with `CLAUDE_AGENT_REVIEW=<repo>#<N>@<sha>` set;
- gives each run 60 minutes of wall-clock time and enough turns for the whole skill, at low CPU priority, and
  retries a timeout once before reporting it;
- reads only `result.json` (verdict, blockers, decisions, run/not-run, review body, report path, head SHA), never
  free text;
- re-checks the head SHA, then posts the review with Dhrutiman's token.

### 8.2 Box load (D5)
- Only one review at a time, box-wide.
- Before starting, check that available memory is at least 8 GB and free disk at least 10 GB. Otherwise wait.
- The stack uses a compose file with per-container `mem_limit` and `cpus`, about 6 GB and 2 CPUs in total. Core
  services only (C2).
- **Every JVM gets an explicit `-Xmx`** (about 768 MB for web, admin and heimdall). Without one, each JVM sizes
  its heap from the host's 15 GB, about 3.9 GB each, and four of them can claim the whole box.
- Tear down after every run, including failed ones (`trap`). This matters because containers run under
  `docker.service`, outside the 12 GB slice.
- If a required CI check is still running, wait up to 30 minutes, then review with it marked pending.
- If the stack or a probe fails for harness reasons, finish with a reading-only review flagged as such (D8). A
  harness failure is never reported as a PR finding.
- The harness (`vylo-dev-env`, stub-keyed) and the skill's scripts must be installed on the box for
  `dhrutiman-review`. Today they exist only on the Mac.

### 8.3 Sign-in, token and usage pauses
This is new code: nothing on the box detects these today, and `logged_in` fails open. A headless run reports a
failed sign-in with **exit code 0**. Observed on the box on 29 Nov: `--output-format json` gives
`"is_error": true`, `"terminal_reason": "api_error"`, `"result": "Not logged in · Please run /login"`. Detection
reads those JSON fields, never the exit code.

Before each run, the runner checks three things:
- the review user's Claude token (R9);
- his GitHub token (`gh-token-check.sh`);
- his Jira token.

If any check fails, or a run hits a usage limit, the runner stops taking entries and keeps the queue. It sends
one message saying what Dhrutiman must do, then resumes on the next successful check. `notify-me` goes through
the Chat bot, not Claude, so it still delivers; verify this during the build.

### 8.4 Approval path
- The Chat bridge recognises `approve <N>` (also `approve <repo>#<N>`) and `yes <N>` **only in Dhrutiman's own
  DM**, and hands them to the runner.
- The runner checks that:
  - the PR is still open;
  - its head is still the SHA in the message he answered;
  - the answer came within 72 hours.
- If the review at that SHA had blockers, the runner asks once more and names them: "approve anyway? reply
  yes <N>" (D7).
- Then the runner, not the model, runs `gh pr review <N> --approve` with a fixed body ("Approved by Dhrutiman
  after the agent review of <sha7>").
- If any check fails, the runner replies with the reason, and requeues if the head moved.

### 8.5 The most the box can carry

Measured on the box on 29 Nov 2026 at 08:32 IST (4 vCPU, 15.4 GB RAM, 2 GB swap, 7 colleague agents):

| | Now | Worst seen |
|---|---|---|
| All colleague agents (`claudeagents.slice`) | 6.0 GB | 9.7 GB (peak since boot, 24 days) |
| Memory available to a review | 10.3 GB | about 4.7 GB (15.4 − 9.7 − about 1 for the system, Docker and the bridge) |
| CPU load average | 0.1 | — |

One review was measured on the box on 29 Nov 2026 (Plan 2, Task 0 and Task 4):
- the core stack idles at about **1.8 GB**: web, admin and heimdall at about 450 MB each with
  `JVM_OPTIONS=-Xms128m -Xmx768m`, Kafka about 310 MB, Mongo about 75 MB, Postgres and Redis under 50 MB;
- its hard caps add up to about 5.5 GB (each JVM 1 GB, Mongo and Kafka 1 GB, Postgres and Redis 256 MB), and the
  review session is held to `MemoryMax=2G`;
- the PR build runs in `maven:3.9-eclipse-temurin-21`, capped at 2 CPUs and 3 GB, and does not overlap the
  stack's peak. Cold build: about 200 s. Stack start to healthy: about 183 s.

So the runner's memory gate is **6 GB available** (not the 8 GB first planned) plus 10 GB free disk.

A full review with the stack (the #779 test run) took **625 s, 46 turns, about $3.6**. A reading-only review takes
about 6 minutes.

- **Concurrency: 1.**
  - One review fits at normal load. At the agents' peak, one does not fit, so the memory gate holds it back.
  - Two never fit at their caps: about 15 GB (two stacks at 5.5 GB, two sessions at 2 GB) against about 10 GB at best. On 4 vCPUs, two builds at once would also stall
    every colleague's agent.
- **Throughput:** one stack run takes about 10–15 minutes (measured: 625 s for #779), so **about 100 reviews a
  day** if the queue never empties. Real throughput is lower when the memory gate
  waits.
- **Demand:** about 1.6 new PRs a day plus re-reviews, so roughly 3–5 runs a day. That is under 5% of the
  box's capacity.
- **What raises the ceiling:**
  - running reading-only reviews (D8) without a stack, which use little memory, beside a stack review;
  - a bigger box;
  - a separate review machine.

  None of these is needed at today's demand.

### 8.6 Guard changes (`claude-guard.sh`), the second line after C1
- When `CLAUDE_AGENT_REVIEW` is set, the guard denies every `gh pr review`, `gh pr comment` and `gh pr edit`,
  every `gh api` write, and every `git push`. Without a token these would fail anyway; the deny gives a clear
  reason instead.
- No change for any other session.
- The box's standing rule changes from "agents never approve" to "an agent never approves. The review runner
  approves one commit, on its owner's Chat yes". Record this in the box `CLAUDE.md` and `context.md`, and as an
  ADR in the agent-box repo.

### 8.7 AudioVerse runs (D12, D13)

AudioVerse CI runs no tests (sonar, Jira, labels and the secret scan only), so a review's own run is the only
place a PR's tests run before merge. About 60% of AudioVerse PRs touch `apps/vylo_chat`, about 40%
`apps/ai_work_flow` (last 40 PRs, 30 Nov).

- **Level 1, every AudioVerse PR, no keys.** Each changed `apps/*` app's own test suite, plus probe tests the
  review writes to prove or kill its own findings, in a throwaway container: no tokens, no Docker socket (tests
  that need testcontainers are reported as not run). Probes live in the run's scratch copy, never in the PR.
- **Level 2, `apps/vylo_chat` PRs, real model.** The voiceLog **master** stack (`up-dir` from the mirror), the
  PR's chat API on it with its own Postgres, then the PR's eval script if it has one, and the review's own
  questions through the API otherwise. Proven by hand on 30 Nov with #333.
- **`apps/ai_work_flow` live runs: not yet.** They need S3 (the transcript) and LangSmith (the classifier prompt),
  which is a separate decision.

**The model proxy (`llm_alias_proxy.py`).** The staging gateway publishes Claude only under Bedrock names
(`bedrock-global-anthropic-claude-sonnet-4-6`, …); AudioVerse asks for prod's `claude-*` names. The runner (root)
starts a stdlib proxy container on `prreview-net` that renames the model, adds the key and forwards. The PR's
containers get a dummy key and the proxy's address, so the PR's code never holds the key.
- Only `POST /v1/messages` and `/v1/chat/completions`; no host port.
- Per run: at most 400 calls and 3,000,000 tokens, then 429.
- One JSON line per call (model asked for, model used, tokens, ms), so the report can say what it cost and which
  model answered.
- **Stand-ins:** `claude-haiku-5-5` → Haiku 4.5, `claude-sonnet-5-5` → Sonnet 5, `claude-opus-5-5` → Opus 4.8. A
  number measured on a stand-in (intent accuracy, latency, cost) is not prod's; every report says so.
- The key lives at `/var/lib/claude-review/<owner>/staging-litellm-key` (root, 600) and reaches only the proxy
  container, read-only.
- **Known exposure, accepted (D13):** anyone in the `docker` group, the review user included, can read the key by
  inspecting the proxy container. C1 still holds for the review session's own environment, files and command
  lines. There is no budget cap on the key itself.

## 9. Open risks

- **R1 Prompt injection.** PR text, code comments, test output and the PR's own build code are all untrusted.
  Mitigations:
  - The session holds no credentials (C1).
  - Approval needs his Chat yes and is carried out by the runner's code.
  - The runner reads only `result.json`.

  Remaining risk: an injected PR could shape the *text* of the review the runner posts under his name. Accepted
  for now. Revisit if it happens.
- **R1b The `docker` group is effectively root.** PR code that runs with Docker access can escape and read any
  user's secrets on the box, Dhrutiman's tokens included. This is the box's existing posture for every colleague,
  but this flow runs other people's code there by design. Mitigations for later: rootless Docker for
  `dhrutiman-review`, or a separate review machine. The review user's Claude token (R9) also sits where PR build
  code could read it. A stolen token could spend Dhrutiman's subscription until he revokes it.
- **R2 Approval = merge.** One approving review from Vylo_reviewer satisfies master. Every "approve N" is a merge
  decision, and the Chat message says so.
- **R3 Box load.** Even capped, a 6 GB stack and a JVM build on 4 vCPUs will slow colleagues' agents during a
  run. Seven colleagues already exceed the "3–5" the limits were sized for. Watch `claude-agent-monitor`. If it
  hurts, move to a separate review machine (the D5 option that was rejected).
- **R4 Long runs.** The skill can take an hour or more on a large PR, and the queue can back up behind it. The
  timeout covers this, and anything stuck is reported.
- **R5 Stack value in phase 1.** If the core stack does not boot on stub keys (C2), phase 1 reviews are
  reading-only.
- **R6 Sign-in expiry.** The review user's token lasts a year (R9), so the weekly "hi" no longer pauses reviews.
  His own GitHub or Jira token expiring still pauses them.
- **R7 Stale approval.** The SHA check covers this. `dismiss_stale_reviews` is off on master, so on GitHub's
  side an approval survives later pushes.
- **R8 Harness drift.** The box's harness copy must track the Mac one. Harness failures are reported as harness,
  never as PR findings.
- **R9 A second sign-in.** `dhrutiman-review` uses a one-year `claude setup-token` token on Dhrutiman's
  subscription, kept at `/var/lib/claude-review/<owner>/review-token` (root, 600) and delivered through
  `LoadCredential`. He makes it once, and again yearly. The docs do not say whether one person's token may be used by
  another Linux user. They describe the token only as an environment variable for headless runs.
- **To verify in the build:**
  - a request-changes review from a Vylo_reviewer member blocks the merge on master (standard GitHub behaviour,
    not yet checked on this repo);
  - `notify-me` delivers while Claude is signed out.

## 10. Left to the builder

- The state file format, the poll query (search API vs. per-repo `requested_reviewers`), and the retry backoff.
- The bridge change for `approve N` / `yes N`: parsing, the DM-only check, and the hand-off to the runner. The
  two-way chat code is in `vylo_agent_rc`, `feat/two-way-chat`.
- The unattended-mode switch in the skill (a flag or a sibling file), and the `result.json` schema.
- The run-folder layout, and how `dhrutiman-review` reads it.
- The capped compose override, and the stub-keyed harness install (step 0 verifies C2).
- Tests in the box bundle's style (`tests/test_*.py|sh`): guard review mode, approval checks, queue and debounce,
  re-review on a new head, and the pauses.
