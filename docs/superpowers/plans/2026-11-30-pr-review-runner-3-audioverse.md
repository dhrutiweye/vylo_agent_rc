# PR review runner, Plan 3: AudioVerse runs (tests + live model) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An AudioVerse PR review runs the changed app's tests and, for `apps/vylo_chat`, the PR's chat service against a real model, instead of only reading.

**Architecture:** Level 1 is a skill script that runs an app's pytest suite in a throwaway container. Level 2 is a skill script that starts the PR's chat API on the existing `prreview` voiceLog stack (voiceLog **master**), talking to models only through `llm_alias_proxy.py`, a container the root runner starts with the staging key and stops after the run. Everything was proven by hand on the box on 30 Nov with AudioVerse#333 (`/srv/prreview/av-proof/step{1,2,3}.sh`).

**Tech Stack:** Python 3 stdlib (runner, proxy), bash (skill scripts), Docker on the box.

**Spec:** `docs/superpowers/specs/2026-11-29-pr-review-agent-design.md` §8.7, D12, D13 (read §8.7 first; C1, C2 and §8.5 for context).

## Global Constraints

- The staging key is read only by the runner (root) from `REVIEW_LLM_KEY_FILE` (default `<REVIEW_STATE_DIR>/<REVIEW_OWNER>/staging-litellm-key`) and reaches **only** the proxy container, mounted read-only at `/run/secrets/llm-key`. Never in argv, never in any env of the review session or of a PR container, never printed or logged.
- PR containers get `ANTHROPIC_API_KEY=via-review-proxy`, `ANTHROPIC_BASE_URL=http://prreview-llm-proxy:4000`, `LITELLM_API_KEY=via-review-proxy`, `LITELLM_BASE_URL=http://prreview-llm-proxy:4000`.
- Proxy container: name `prreview-llm-proxy`, network `prreview-net`, label `claude-review.llm-proxy=1` (NOT `com.docker.compose.project=prreview`, so `down-all` does not sweep it mid-run), image `python:3.12-slim`, `--memory 256m --read-only --tmpfs /tmp`, no published port, env `LLM_PROXY_MAX_REQUESTS` / `LLM_PROXY_MAX_TOKENS` from config (defaults 400 / 3000000), `LLM_PROXY_UPSTREAM` from `REVIEW_LLM_UPSTREAM` (default `https://litellm.staging-we.com`).
- Usage log: `<run_dir>/llm/usage.jsonl`, directory created by the runner, readable by the review user (the report quotes cost and which model answered).
- Every container a skill script starts carries `--label com.docker.compose.project=prreview` so `pr-stack.sh down-all` removes it; every image it builds is named `prreview-*`.
- No Docker socket mounted into any container. No `-e` that passes host env through.
- Repos: `REVIEW_LLM_REPOS` default `WeyeTech/AudioVerse` (a repo there gets the proxy and the Level 2 env); the box env adds AudioVerse to `REVIEW_STACK_REPOS` (so the memory gate and teardown cover it).
- Tests: Python `python3 -m unittest discover -s tests -p "test_*.py"` (pytest is not installed on the Mac); shell suites `bash tests/test_*.sh`. Pre-existing Mac failures (test_agent_run, test_audit_report, test_guard, test_sessions_enable) are not yours.
- Never edit outside `claude-agent-box/` and this plan's spec. Commit per task.

## Review Focus

1. Proxy left running after a crash or timeout → next run's `docker run --name prreview-llm-proxy` fails: start must `docker rm -f` first; `_teardown` must remove it too.
2. A voiceLog review's `down-all` while an AudioVerse run is active: concurrency is 1, but the proxy label must still keep `down-all` from touching it.
3. Upstream streaming (SSE) must pass through byte-for-byte; a client disconnect mid-stream must not crash the proxy thread loop.
4. `av-test.sh` on an app whose deps fail to install must print a one-line "not run: <why>" and exit non-zero, never hang.
5. `av-chat.sh up` when the voiceLog master stack is already up (a re-run) must reuse it, not rebuild.

---

### Task 1: The model proxy, tested and installed

**Files:**
- Modify: `claude-agent-box/usr/local/lib/claude-agent/llm_alias_proxy.py` (exists; proven on the box)
- Create: `claude-agent-box/tests/test_llm_alias_proxy.py`
- Modify: `claude-agent-box/install-box.sh` (add `put 644 usr/local/lib/claude-agent/llm_alias_proxy.py`), and `tests/test_install_files.sh` if it lists installed files

**Interfaces — Produces:** `map_model(str) -> (str, bool)`, `usage_from_json(bytes) -> (int, int)`, `usage_from_sse_line(bytes) -> (int, int)`, `Budget(max_requests, max_tokens).take() -> str|None / .spend(int)`, `Proxy(upstream, key, usage_log, budget)`, `make_handler(proxy)`, `main()`.

- [ ] Tests first, then fix whatever they find. Required tests:
  - `map_model`: `claude-sonnet-4-6` → `bedrock-global-anthropic-claude-sonnet-4-6`, not substituted; `claude-haiku-5-5` → `bedrock-global-anthropic-claude-haiku-4-5`, substituted; `gpt-5.2` passes through unchanged.
  - `usage_from_json` reads Anthropic (`input_tokens` + cache read/creation) and OpenAI (`prompt_tokens`/`completion_tokens`); garbage → (0, 0).
  - `usage_from_sse_line`: `message_start` (usage under `message`), `message_delta` (top-level usage), an OpenAI chunk with `usage`, a non-`data:` line and bad JSON → (0, 0).
  - `Budget`: the (max+1)th `take()` returns a reason; token ceiling refuses once `spend` reaches it.
  - End to end, with a fake upstream `ThreadingHTTPServer` on an ephemeral port and the proxy served by `ThreadingHTTPServer(("127.0.0.1", 0), make_handler(proxy))`:
    - non-streaming POST `/v1/messages` with `Authorization: Bearer dummy`: upstream sees the renamed model, `authorization: Bearer <test key>` and `x-api-key: <test key>`, never `dummy`; client gets upstream's body; one usage row with tokens and `substituted`.
    - SSE response (`content-type: text/event-stream`, three events incl. `message_start` and `message_delta` with usage): client receives the same bytes; usage row has both token counts.
    - `GET /health` 200; `POST /v1/other` 404; with `max_requests=1` the second call is 429 and upstream saw one.
    - the usage log file contains neither the key nor any request body text.
    - upstream unreachable → 502, row with `status 502`.
- [ ] Make `BrokenPipeError`/`ConnectionResetError` while writing to the client end that request quietly (logged row, no traceback storm).
- [ ] Run `python3 -m unittest tests.test_llm_alias_proxy -v` → all pass; run the full Python suite, report counts.
- [ ] Commit `feat(review): model-name proxy for AudioVerse runs, tested`.

### Task 2: Runner, prepare, session and config

**Files:**
- Modify: `claude-agent-box/usr/local/lib/claude-agent/review_config.py`, `review_prepare.py`, `review_session.py`, `review_runner.py`, `usr/local/bin/claude-review-runner` (`SystemHost`), `etc/claude-code/review-runner.env` (document new keys)
- Tests: `tests/test_review_config.py`, `test_review_prepare.py`, `test_review_session.py`, `test_review_runner.py`

**Interfaces:**
- Consumes: Task 1's proxy file at `/usr/local/lib/claude-agent/llm_alias_proxy.py`.
- Produces:
  - config defaults `REVIEW_LLM_REPOS="WeyeTech/AudioVerse"`, `REVIEW_LLM_KEY_FILE=""` (empty = `<REVIEW_STATE_DIR>/<REVIEW_OWNER>/staging-litellm-key`), `REVIEW_LLM_UPSTREAM="https://litellm.staging-we.com"`, `REVIEW_LLM_MAX_REQUESTS="400"`, `REVIEW_LLM_MAX_TOKENS="3000000"`; `REVIEW_LLM_REPOS` parsed as a list like `REVIEW_REPOS`.
  - `review_session.llm_repos(limits) -> list[str]`.
  - `SystemHost.start_llm_proxy(run_dir) -> bool` and `SystemHost.stop_llm_proxy() -> None` (never raise). Start: `docker rm -f prreview-llm-proxy`, create `<run_dir>/llm` (0755, root), then `docker run -d` exactly as Global Constraints, mounting the proxy file read-only at `/app/proxy.py`, the key file read-only at `/run/secrets/llm-key`, `<run_dir>/llm` at `/var/log/llm-proxy`, command `python /app/proxy.py`; then wait up to 20 s for `docker exec prreview-llm-proxy python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:4000/health')"` to succeed. Missing key file → False and a log line naming the file (not its content).
  - `prepare(..., voicelog_master=False)`: when True, also writes `in/voicelog-master/` = `git -C /srv/vylo/mirrors/voiceLog.git archive refs/heads/master` extracted, readable by the review user (same ownership handling as `in/src`).
- [ ] Runner: for an entry whose repo is in both `stack_repos` and `llm_repos` with `REVIEW_STACK` on: prepare with `voicelog_master=True`; start the proxy before launch (False → fail the run with reason `llm proxy did not start`, no session); stop the proxy in `_finish` (every outcome) and in `_teardown`.
- [ ] `launch_argv`: for such an entry, in addition to `PR_STACK_PROJECT`/`PR_REVIEW_WORK`, set `AV_LLM_BASE_URL=http://prreview-llm-proxy:4000`, `AV_LLM_USAGE_LOG=<run_dir>/llm/usage.jsonl`, `VL_MASTER_DIR=<run_dir>/in/voicelog-master`. A stack repo not in `llm_repos` gets none of these. Assert in a test that no env value contains the key file's content and no `--setenv` names the key file.
- [ ] Tests for each bullet above (fake host, as the existing runner tests do), including: proxy stopped after a failed run, after a timeout, and on teardown; start failure fails the entry without launching.
- [ ] Full Python suite + `bash tests/test_review_admin.sh` + `bash tests/test_install_files.sh` pass. Commit `feat(review): runner starts the model proxy and voiceLog master for AudioVerse runs`.

### Task 3: Skill scripts and the review's instructions

**Files:**
- Create: `claude-agent-box/usr/local/share/claude-agent/review/skill/voicelog-pr-review/scripts/av-test.sh`, `av-chat.sh`
- Modify: `install-box.sh` if scripts are listed one by one; `usr/local/share/claude-agent/review/UNATTENDED.md`; `usr/local/share/claude-agent/review/README.md`
- Test: `claude-agent-box/tests/test_av_scripts.sh` (a fake `docker` on PATH that records argv, like `test_pr_stack_box_mode.sh`)

**Interfaces — Consumes:** env from Task 2 (`PR_STACK_PROJECT=prreview`, `PR_REVIEW_WORK`, `AV_LLM_BASE_URL`, `AV_LLM_USAGE_LOG`, `VL_MASTER_DIR`); `pr-stack.sh up-dir`, `login.sh`.

- [ ] `av-test.sh <src-root> <app> [probe.py ...]`: pick the image from `apps/<app>/Dockerfile`'s first `FROM python:<ver>` (fallback `python:3.12-slim`); `tar` `apps/<app>` + `libs/` (+ probes copied into `apps/<app>/tests/review_probes/` with an empty `__init__.py`) piped into `docker run -i --rm --label com.docker.compose.project=prreview --memory 3g --cpus 2 <image>`, which runs `pip install -q poetry==2.1.3`, `poetry config virtualenvs.create false`, `poetry install -q --with dev` (failure → print `av-test: not run: dependency install failed` + last 20 lines, exit 3), then `python -m pytest -q -p no:cacheprovider -o log_cli=false` (+ `-rfE`), printing the summary line. Exit with pytest's code. A `--only <path>...` option limits pytest to given test paths.
- [ ] `av-chat.sh` (requires `PR_STACK_PROJECT=prreview` and `AV_LLM_BASE_URL`, else exits 2 with why):
  - `up <src-root> <tag> [KEY=VAL ...]`: if `prreview-admin-1` is not healthy (`curl -sf http://127.0.0.1:28081/admin/actuator/health`), run `pr-stack.sh up-dir "$VL_MASTER_DIR" master`; start `prreview-vylo-chat-postgres` (`postgres:16-alpine`, `--network-alias vylo-chat-postgres`, `--memory 512m`, user/password/db `vylo`/`vylo`/`vylo_chat`, wait `pg_isready`); `docker build -q -f apps/vylo_chat/Dockerfile -t prreview-vylo-chat:<tag> <src-root>`; run the migrate once (`python -m vylo_chat.store.migrate`, `MIGRATE_RUN_ALEMBIC=true`); start `prreview-vylo-chat-api` (`--memory 1g`, `-p 127.0.0.1:28058:8080`) with the env block of `/srv/prreview/av-proof/step2.sh` on the box (copy it verbatim into the brief: DATABASE_URL, REDIS_URL `redis://prreview-redis-1:6379/5`, VYLO_ADMIN `http://prreview-admin-1:8080/admin`, VYLO_AUTH_MODE introspect, VYLO_CHAT_RESPONDER agent, WORKER_IN_PROCESS true, ASK_TESTING_CHIPS true, ASK_QUESTIONS_PER_HOUR 200, DAILY_COST_CAP_USD 5, RUN_MAX_COST_USD 0.75, the four proxy vars, VYLO_CHAT_DEFAULT_MODEL sonnet, LANGSMITH_TRACING false) plus each `KEY=VAL` argument (keys must match `^[A-Z][A-Z0-9_]*$`, and none may be one of the proxy or DB vars); wait for `/api/v1/health`; `login.sh pr<tag>-a@example.test "$PR_REVIEW_WORK/chat-jwt"`. Re-running `up` replaces the api container (new flags) without rebuilding the stack.
  - `ask "<question>" [capability]` (default `ask_my_memory`): `POST /api/v1/threads {"scope":{"type":"MEMORY"}}` → `id`; `POST /api/v1/threads/<id>/runs {"capability":..,"message":..}` → run id (`id` or `run_id`); `GET .../runs/<run>/stream` (`Accept: text/event-stream`) until the `answer.ready` event; print that event's JSON and the elapsed ms. Bearer token from the jwt file, never printed.
  - `script <path-in-apps/vylo_chat> [args...]`: run that PR script inside `docker run --rm --network container:prreview-vylo-chat-api --label com.docker.compose.project=prreview -v <src>/apps/vylo_chat:/eval:ro -w /eval prreview-vylo-chat:<tag>` with an `--env-file` (mode 600, deleted after) holding `VYLO_EVAL_TOKEN` and `DATABASE_URL=postgresql://vylo:vylo@vylo-chat-postgres:5432/vylo_chat`; base URL for the script is `http://localhost:8080`. `pip install -q pyyaml` first if `import yaml` fails.
  - `usage`: summarise `$AV_LLM_USAGE_LOG` per (requested, upstream): calls, tokens, average ms, and flag stand-ins.
  - `down`: remove api + chat postgres containers and `prreview-vylo-chat:*` images (the voiceLog stack is left to `down-all`).
- [ ] `UNATTENDED.md`: an "AudioVerse PRs" section. Level 1 always (`av-test.sh` per changed `apps/*`; write probe tests for your blockers and run them with `--only`; probes never go into the PR). Level 2 when `apps/vylo_chat` changed and `AV_LLM_BASE_URL` is set: `av-chat.sh up` with the PR's new flags in the states the rollout plan names, run the PR's eval script if it has one (`av-chat.sh script`), otherwise ask your own questions, then `av-chat.sh usage`. The report's Impact names every stand-in model and says the numbers are not prod's, and gives the run's cost from `usage`. `ai_work_flow`, `scheduler`, `eval_harness`: Level 1 only; say "not run live: needs S3 and LangSmith". Never read `/run/secrets`, never `docker inspect`/`exec` the proxy. `not_run_reason` vocabulary: add `"tests only: no live run for <app>"`.
- [ ] README: a short "AudioVerse runs" section (what runs, the key file, the stand-ins, cost per #333 run ≈ $0.06).
- [ ] `tests/test_av_scripts.sh`: fake docker records argv; assert no `-v /var/run/docker.sock`, every `docker run` has the prreview label, `up` refuses a `KEY=VAL` that sets `ANTHROPIC_API_KEY`, `av-test.sh` picks `python:3.10.12-slim` from a Dockerfile saying so, missing `AV_LLM_BASE_URL` exits 2. Run it and the other shell suites. Commit `feat(review): AudioVerse test and live-chat scripts for reviews`.
