# PR Review Runner, Plan 2: the test stack on the box

> **For agentic workers:** REQUIRED SUB-SKILL: use superpowers:subagent-driven-development (recommended) or
> superpowers:executing-plans to implement this plan task by task. Steps use checkbox (`- [ ]`) syntax for tracking.
>
> **Execution (Dhrutiman, 29 Nov):** subagent-driven. Every implementer and reviewer subagent runs on **Sonnet 5.5**
> (Agent tool `model: "sonnet"`). The final whole-branch review also runs on Sonnet 5.5 unless he says otherwise.

**Goal:** Reviews from Plan 1 also bring the PR up on a capped core stack on the box. They verify its claims, run
regression on the areas it touches, and measure impact. When the stack cannot run, the review falls back to
reading-only (D8).

**Architecture:**
- The review user runs the skill's `pr-stack.sh` against the runner's prepared source tree.
- The stack is a compose project of its own (`prreview`), on its own ports, with fresh volumes per run, hard
  memory and CPU caps, and a JVM `-Xmx`.
- The runner gates each start on free memory and disk, and always tears the stack down.

**Tech stack:** Docker Compose, bash, and the `vylo-dev-env` harness with stub keys.

**Spec:** `docs/superpowers/specs/2026-11-29-pr-review-agent-design.md` (§6.3, §8.2, §8.5, C2).
**Depends on:** Plan 1 merged on `feat/pr-review-runner`.

## Global Constraints

- Allow one stack at a time, box-wide. Start one only when `MemAvailable ≥ 8 GB` and free disk on `/` ≥ 10 GB.
  Otherwise wait and retry each tick.
- Caps: a total of about 6 GB and 2 CPUs. Each JVM (web, admin, heimdall, baseline web) gets
  `JAVA_TOOL_OPTIONS=-Xmx768m`.
- Core services only: web, admin, heimdall, Mongo, Postgres, Redis, Kafka. No STT, no AudioVerse, no S3, no real
  keys. A PR that needs the pipeline or S3 gets `ran_on_stack: false` with the reason.
- Compose project `prreview`, ports 28080–28082 and baseline 28090, so it never collides with a colleague's stack
  on the shared Docker daemon. Its volumes are created and removed with each run (`down -v`).
- Teardown is the runner's job too, in a `finally`, so a killed session cannot leave a stack running.

## Review Focus

1. **The stack fails to boot on stub keys.** Write `ran_on_stack: false` with
   `not_run_reason: "stack did not start: <service>"` and post a reading-only review. Never report it as a PR
   finding. (Task 2)
2. **The session is killed by the timeout while the stack is up.** The runner's teardown removes the `prreview`
   project and its volumes. (Task 3)
3. **A colleague runs their own `vylo-dev` stack at the same time.** Neither touches the other's containers,
   ports or volumes. (Task 1)
4. **Memory drops below the gate in the middle of a run.** The run continues, because the caps hold it. The next
   start waits. (Task 3)
5. **The previous run's data leaks into the next.** It cannot: volumes are fresh each run. (Task 1)

---

### Task 0: Go / no-go. Does the core stack start with stub keys? (on the box)

- [ ] Copy `vylo-dev-env` to `/home/dhrutiman-review/vylo-dev-env` with an `.env` in which **every** key is a stub
  (`stub`), `AWS_PROFILE` unset and S3 unused.
- [ ] As `dhrutiman-review`, bring up the infrastructure and the three services from `origin/master` images with
  the caps from Task 1.
- [ ] Check that `actuator/health` returns 200 on all three, and run `login.sh` plus a `GET /api/v1/info` as a
  TE000 user.
- [ ] Measure the peak memory with `docker stats` and write it in the spec's §8.5 table, replacing the 6.5 GB
  estimate.
- [ ] **Stop here and tell Dhrutiman** if any service fails to start, naming the key or bucket it needs. Plan 2
  continues only on his go.

### Task 1: An isolated, capped stack (`pr-stack.sh` box mode)

**Files:**
- Modify: `usr/local/share/claude-agent/review/skill/voicelog-pr-review/scripts/pr-stack.sh`
- Create: `usr/local/share/claude-agent/review/compose/prreview-caps.yml`
- Test: `tests/test_pr_stack_box_mode.sh` (stubs `docker` and `mvn` on PATH and records their calls)

**Interfaces:**
- `pr-stack.sh up-dir <dir> <tag>`: builds from a prepared tree with no fetch and no git credentials.
  `baseline-dir <dir> <tag>` does the same for the baseline. `down-all`.
- With `PR_STACK_PROJECT=prreview`, every compose call gets `-p prreview` and the caps file, and the port
  variables point at 28080–28082 and 28090. `down` uses `-v`.
- `prreview-caps.yml`:
  - `mem_limit` and `cpus` per service (web, admin and heimdall 1 GB / 0.5 each; Mongo 1 GB; Kafka 1 GB; Postgres
    and Redis 256 MB);
  - `JAVA_TOOL_OPTIONS: -Xmx768m` on the JVM services.

- [ ] **Write the failing tests:**
  - `up_dir_never_calls_git_fetch`
  - `every_compose_call_has_project_prreview_and_caps_file`
  - `down_removes_volumes`
  - `jvm_services_get_xmx768m`
  - `default_mode_unchanged`: without `PR_STACK_PROJECT`, the argv is identical to today's.
- [ ] Run, expect FAIL; implement; run, expect PASS; commit.

### Task 2: The skill uses the stack, and falls back honestly

**Files:**
- Modify: `usr/local/share/claude-agent/review/UNATTENDED.md`. Replace the Plan 1 "always ran_on_stack: false"
  rule with:
  - bring up the stack with `up-dir` on `in/src`;
  - verify the claims and run regression on the touched endpoints and their callers (`make modules` for the diff);
  - run the impact probes;
  - set `ran_on_stack` accordingly;
  - when a service fails to start, set `not_run_reason: "stack did not start: <service>"`, and set it the same
    way for a PR that needs the pipeline or S3.
- Test: extend `tests/test_review_result.py` with `test_unattended_md_requires_reason_when_not_run`. Every
  `ran_on_stack:false` example in UNATTENDED.md has a reason, and `review_result.load` refuses a `false` with no
  reason.
- [ ] Run, expect FAIL; implement; run, expect PASS; commit.

### Task 3: The runner gates and tears down

**Files:**
- Modify: `usr/local/lib/claude-agent/review_runner.py`
- Modify: `review-runner.env`: `REVIEW_STACK=1`, `REVIEW_MIN_MEM_GB=8`, `REVIEW_MIN_DISK_GB=10`
- Modify: `add-review-user.sh`: add `dhrutiman-review` to the `docker` group when `REVIEW_STACK=1`
- Test: `tests/test_review_runner.py`

**Interfaces:**
- `host.mem_available_gb() -> float` and `host.disk_free_gb() -> float`. `host.teardown()` runs
  `docker compose -p prreview down -v` as the review user.

- [ ] **Write the failing tests:**
  - `test_waits_while_memory_below_gate_then_starts`
  - `test_teardown_runs_after_ok_failed_and_timeout`
  - `test_stack_off_skips_gate`
- [ ] Run, expect FAIL; implement; run, expect PASS; commit.

### Task 4: On the box

- [ ] Deploy. With `REVIEW_DRY_RUN=1`, `request-review` one small PR and one PR that touches an endpoint.
  Expected: both dry-run reviews say "run on stack", and `docker ps` shows no `prreview` containers afterwards.
- [ ] During the run, watch `claude-agent-monitor` and `free -m`. Record the peak in the spec's §8.5.
- [ ] Hand back to Dhrutiman with the measured numbers.
