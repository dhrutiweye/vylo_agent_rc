"""The PR review runner: picks up review requests and runs one unattended review at a time. Root service logic.

Runner(host, cfg, now).tick() is called every 30 s by /usr/local/bin/claude-review-runner. One tick drains the inbox
the chat bridge fills, polls GitHub (every REVIEW_POLL_SECONDS), checks on the running review, and starts the next
queued one. Only this single thread touches the queue and the offers file.

Trust: the model session holds no GitHub, Jira or LiteLLM credential. It leaves out/result.json; this module reads it
(review_result), re-checks the PR head and only then posts, as the owner, with commit_id = the head sha that was
reviewed. In dry run (REVIEW_DRY_RUN) nothing is posted; the would-be review goes to the owner's Chat marked [dry run].

State under <REVIEW_STATE_DIR>/<owner>/: queue.json, offers.json, runner.json
({last_poll, pause, current, resume_notice, last_pause_reason}), inbox/ (bridge) and runs/ (run folders).

`host` provides: gh, jira, run(argv, stdin=None), notify(text), notify_person(name, text), read_inbox(),
launch(argv, out_path) -> handle.poll(), running_review_units(), mem_available_gb(), disk_free_gb(),
teardown(deep=False) -> bool (the stack down, build cache capped; deep: the lower cap; never raises), start_llm_proxy(run_dir) -> bool and stop_llm_proxy() (never raise), uid(user), owner_home(), owner_ids() -> (uid, gid), gh_ok(), jira_ok().
Stdlib only.
"""
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import time

import agent_outbox
import review_approve
import review_github
import review_prepare
import review_queue
import review_result
import review_session

log = logging.getLogger("claude-review-runner")

NEVER_COVERED = ("aggregator-nginx-conf", "signal-x-console", "we-gitops-k8s")
REQUIRED_CHECKS = ("checker / validate-pr-label", "Convention checks", "Convention suite requested",
                   "make verify", "make features")
PENDING_STATES = ("queued", "in_progress", "pending")
PRUNE_AGE_S = 30 * 86400
MAX_ATTEMPTS = 2
MAX_INBOX_BYTES = 16384
RUN_DIR_NAME = re.compile(r"^[A-Za-z0-9_.-]+-\d+-[0-9a-f]{7}$")
UNIT_PREFIX = "claude-review-"
INCOMPLETE_TITLE = "Review could not complete"  # the fallback blocker UNATTENDED.md tells the session to write
MAX_ERR_BYTES = 1 << 20
ERR_TAIL_LINES = 20
REPORT_CACHE = os.path.join(".cache", "pr-reviews")
MANY_UNITS = 99  # "assume busy": returned when systemctl cannot be asked

PAUSE_TEXT = {
    "github": "Reviews paused: your GitHub token on the box failed. Ask the admin to run set-gh-token.sh.",
    "jira": "Reviews paused: your Jira token failed. Ask the admin to run set-jira-token.sh.",
    "signin": "Reviews paused: the review user's Claude token was refused. Run `claude setup-token`, then ask the "
              "admin to run set-review-token.sh.",
    "usage": "Reviews paused: your Claude usage limit was reached. I'll try again in 30 minutes.",
}


HELD_REASON = "output held: it contained the model key"


def _strings(v):
    if isinstance(v, str):
        yield v
    elif isinstance(v, dict):
        for x in v.values():
            yield from _strings(x)
    elif isinstance(v, (list, tuple)):
        for x in v:
            yield from _strings(x)


def count_review_units(text, review_user):
    """Run units in `systemctl list-units --plain --no-legend` output: claude-review-<user>.<pr>.<ts>.service, the
    shape review_session.launch_argv uses. Other claude-review-* units (the runner itself) do not count."""
    n = 0
    for line in text.splitlines():
        parts = line.split()
        if not parts or not parts[0].startswith(UNIT_PREFIX):
            continue
        stem = parts[0][len(UNIT_PREFIX):]
        if stem.endswith(".service"):
            stem = stem[:-len(".service")]
        f = stem.split(".")
        if len(f) == 3 and f[0] == review_user and f[1].isdigit() and f[2].isdigit():
            n += 1
    return n


def running_review_units(review_user, run=subprocess.run):
    """How many review runs are alive, also ones started before the runner restarted. If systemctl cannot be
    asked, a large number: no new run starts."""
    try:
        r = run(["systemctl", "list-units", "--type=service", "--state=active,activating,deactivating",
                 "--no-legend", "--plain", UNIT_PREFIX + "*"], capture_output=True, text=True)
    except (OSError, subprocess.SubprocessError):
        return MANY_UNITS
    if r.returncode != 0:
        return MANY_UNITS
    return count_review_units(r.stdout, review_user)


def read_err_tail(path):
    """The last 20 lines of the review unit's stderr file, reading at most its last 1 MB. "" if it cannot be read.
    Only ever logged by the runner, never sent to Chat."""
    try:
        with open(path, "rb") as f:
            size = os.fstat(f.fileno()).st_size
            f.seek(max(0, size - MAX_ERR_BYTES))
            data = f.read(MAX_ERR_BYTES)
    except OSError:
        return ""
    return "\n".join(data.decode("utf-8", "replace").splitlines()[-ERR_TAIL_LINES:])


def read_inbox_dir(inbox_dir):
    """Read and delete the bridge's message files. Only plain files of at most 16 KB are read (no symlinks); a
    symlink, an oversized or an unreadable file is deleted unread, anything else (a directory, a pipe) is skipped."""
    out = []
    try:
        names = sorted(n for n in os.listdir(inbox_dir) if n.endswith(".json"))
    except OSError:
        return out
    for name in names:
        path = os.path.join(inbox_dir, name)
        data = None
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            if os.path.islink(path):
                _unlink(path)
            continue
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            os.close(fd)
            continue
        with os.fdopen(fd, "rb") as f:
            if st.st_size <= MAX_INBOX_BYTES:
                data = f.read(MAX_INBOX_BYTES + 1)
        _unlink(path)
        if data is None:
            log.warning("inbox: dropped oversized %s", name)
            continue
        try:
            out.append(json.loads(data))
        except ValueError:
            log.warning("inbox: dropped unreadable %s", name)
    return out


def _unlink(path):
    try:
        os.remove(path)
    except OSError:
        pass


class Runner:
    def __init__(self, host, cfg, now=time.time):
        self.host, self.cfg, self.now = host, cfg, now
        self.dry_run = bool(cfg["REVIEW_DRY_RUN"])
        self.stack = bool(cfg.get("REVIEW_STACK"))
        self.base = os.path.join(cfg["REVIEW_STATE_DIR"], cfg["REVIEW_OWNER"])
        self.runs_dir = os.path.join(self.base, "runs")
        for d in (self.base, self.runs_dir):
            os.makedirs(d, exist_ok=True)
            os.chmod(d, 0o711)  # the review user walks down to its own run folder
        self.state_path = os.path.join(self.base, "runner.json")
        self.covered = [r for r in cfg["REVIEW_REPOS"] if r.split("/", 1)[-1] not in NEVER_COVERED]
        self.queue = review_queue.Queue(os.path.join(self.base, "queue.json"), now)
        self.offers = review_approve.Offers(
            os.path.join(self.base, "offers.json"), now, dry_run=self.dry_run,
            window_s=cfg["REVIEW_APPROVE_WINDOW_SECONDS"], repos=self.covered, approver=cfg["REVIEW_OWNER_NAME"],
            owner_login=cfg["REVIEW_GH_LOGIN"])
        self.handle = None
        self.current_entry = None
        self.state = self._read_state()
        self.queue.recover()          # a run the restart cut off is queued again
        self.state["current"] = None  # and its unit, if still alive, is seen by running_review_units()
        self._wait_logged = False
        self._wait_torn_down = False
        if self.stack and self.host.running_review_units() == 0:
            self._teardown()          # whatever a crash left of the stack
        self._prune()
        self._save_state()

    # ------------------------------------------------------------------ state
    def _read_state(self):
        try:
            with open(self.state_path) as f:
                d = json.load(f)
            if isinstance(d, dict):
                return d
        except (OSError, ValueError):
            pass
        return {"last_poll": None, "pause": None, "current": None}

    def _save_state(self):
        tmp = self.state_path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(self.state, f, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.state_path)

    # ------------------------------------------------------------------ run folders
    def _run_dir_ok(self, path):
        """A real directory (not a link) directly under runs/ with the <name>-<pr>-<sha7> shape."""
        return (os.path.dirname(os.path.abspath(path)) == os.path.abspath(self.runs_dir)
                and RUN_DIR_NAME.match(os.path.basename(path)) is not None
                and not os.path.islink(path) and os.path.isdir(path))

    def _remove_inputs(self, run_dir):
        """The run is over: the source tree and inputs go; out/, review-body.md and session.json stay."""
        if not self._run_dir_ok(run_dir):
            return
        inp = os.path.join(run_dir, "in")
        if os.path.isdir(inp) and not os.path.islink(inp):
            shutil.rmtree(inp, ignore_errors=True)

    def _prune(self):
        for e in self.queue.prune(PRUNE_AGE_S):
            path = os.path.join(self.runs_dir, "%s-%d-%s" % (e.repo.split("/", 1)[-1], e.pr, e.sha[:7]))
            if self._run_dir_ok(path):
                shutil.rmtree(path, ignore_errors=True)

    # ------------------------------------------------------------------ tick
    def tick(self):
        self._drain_inbox()
        self._poll()
        self._check_current()
        self._lift_pause()
        self._start_next()

    # ------------------------------------------------------------------ 1. inbox
    def _drain_inbox(self):
        for msg in self.host.read_inbox():
            kind = msg.get("kind") if isinstance(msg, dict) else None
            try:
                if kind == "approve":
                    self.host.notify(self.offers.handle(str(msg.get("text", "")), self.host.gh, self.queue))
                elif kind == "review":
                    self._push_request(msg)
                else:
                    log.warning("inbox: dropped a message of kind %r", kind)
            except Exception:  # noqa: BLE001 - one bad message must not stop the tick
                log.exception("inbox: could not handle a %r message", kind)

    def _push_request(self, msg):
        who, repo = msg.get("from"), str(msg.get("repo", ""))
        try:
            n = int(msg.get("pr"))
        except (TypeError, ValueError):
            n = None
        if not who or n is None:
            log.warning("inbox: review message without a usable from/pr")
            return
        owner = self.cfg["REVIEW_OWNER_NAME"]

        def reply(text):
            self.host.notify_person(who, text)

        if repo not in self.covered:
            return reply("I don't review %s." % repo)
        try:
            pr = self.host.gh.pr(repo, n)
        except review_github.GitHubError:
            return reply("Could not check that PR, try again.")
        by_owner = self._is_owner_name(who)
        own = self._is_own(pr)
        if pr["draft"] and not (by_owner and own):   # the owner may ask for a second opinion on their own draft
            return reply("#%d is a draft; ask again when it is ready." % n)
        if pr["state"] != "open" or pr["merged"]:
            return reply("#%d is %s." % (n, "merged" if pr["merged"] else "closed"))
        if own and not by_owner:
            return reply("#%d is %s's own PR." % (n, owner))
        if pr["base"] != "master":
            return reply("#%d does not target master." % n)
        result = self.queue.offer(review_queue.Entry(repo, n, pr["head_sha"], "push", pr["size"], requested_by=who))
        if result == "duplicate":
            if self.queue.reviewed_sha(repo, n) == pr["head_sha"]:
                return reply("#%d was already reviewed at its latest commit." % n)
            return reply("#%d is already queued." % n)
        reply("Queued #%d for %s's agent (position %d)" % (n, owner, self._position(repo, n)))

    def _is_owner_name(self, name):
        """The bridge sends the people-store name (set by the box admin, never by a user); on this box the owner's is
        their Linux user name, so both it and REVIEW_OWNER_NAME count, case-insensitively, like notify_person."""
        return str(name).lower() in (str(self.cfg["REVIEW_OWNER_NAME"]).lower(), str(self.cfg["REVIEW_OWNER"]).lower())

    def _is_own(self, pr):
        """The owner's own PR (GitHub logins are case-insensitive)."""
        return str(pr.get("author", "")).lower() == str(self.cfg["REVIEW_GH_LOGIN"]).lower()

    def _position(self, repo, n):
        queued = sorted((e for e in self.queue.entries() if e.status == "queued"),
                        key=lambda e: (review_queue.PRIORITY.get(e.source, 9), e.size, e.queued_at))
        for i, e in enumerate(queued, 1):
            if (e.repo, e.pr) == (repo, n):
                return i
        return len(queued)

    # ------------------------------------------------------------------ 2. poll
    def _poll(self):
        if self.cfg["REVIEW_POLL_SECONDS"] <= 0:          # 0 = GitHub poll off: only requests sent through Chat
            return
        last = self.state.get("last_poll")
        if last is not None and self.now() - last < self.cfg["REVIEW_POLL_SECONDS"]:
            return
        # Only an open review request queues a review: the first one, or the author's "Re-request review" after
        # fixing. A push alone never does, so a run of fix-up commits is reviewed once, when the author asks.
        # A head already reviewed is a duplicate, so a request left open at that head does not run it again.
        try:
            for repo in self.covered:
                for p in self.host.gh.requested(repo):
                    self.queue.offer(review_queue.Entry(repo, p["number"], p["head_sha"], "github", p["size"]))
        except review_github.GitHubError as e:
            log.warning("poll failed, will retry: %s", e)
            return
        self._prune()
        self.state["last_poll"] = self.now()
        self._save_state()

    # ------------------------------------------------------------------ 3. running run
    def _check_current(self):
        cur = self.state.get("current")
        if not cur or self.handle is None:
            return
        rc = self.handle.poll()
        if rc is None:
            return
        entry, self.current_entry, self.handle = self.current_entry, None, None
        try:
            self._finish(entry, cur, rc)
        except Exception:  # noqa: BLE001 - never leave the entry running
            log.exception("review of #%d: internal error", entry.pr)
            self._fail(entry, "internal error")
        finally:
            self._stop_proxy()
            self._teardown()
            self._remove_inputs(cur["run_dir"])
            self.state["current"] = None
            self._save_state()

    def _stop_proxy(self):
        """The model proxy goes away whenever a run ends or fails to start. Never changes an entry's outcome."""
        if not self.stack:
            return
        try:
            self.host.stop_llm_proxy()
        except Exception:  # noqa: BLE001
            log.exception("model proxy stop raised")

    def _teardown(self, deep=False):
        """The stack comes down whenever a run ends, whatever the outcome. Never changes an entry's outcome.
        deep: also cap the build cache lower (the gate is waiting for disk)."""
        if not self.stack:
            return
        self._stop_proxy()
        try:
            if not (self.host.teardown(deep=True) if deep else self.host.teardown()):
                log.warning("stack teardown failed")
        except Exception:  # noqa: BLE001
            log.exception("stack teardown raised")

    def _stack_ready(self):
        """False (and one log line per wait) while free memory or disk is under the gate."""
        mem, disk = self.host.mem_available_gb(), self.host.disk_free_gb()
        need_mem, need_disk = self.cfg["REVIEW_MIN_MEM_GB"], self.cfg["REVIEW_MIN_DISK_GB"]
        if mem >= need_mem and disk >= need_disk:
            self._wait_logged = False
            self._wait_torn_down = False
            return True
        if not self._wait_logged:
            self._wait_logged = True
            low = []
            if mem < need_mem:
                low.append("memory %.1f GB < %d GB" % (mem, need_mem))
            if disk < need_disk:
                low.append("disk %.1f GB < %d GB" % (disk, need_disk))
            log.info("waiting for memory/disk: %s", ", ".join(low))
        return False

    def _stack_ready_or_clear(self):
        """The gate; if it fails with no run and no review unit alive, a leftover stack may be what holds the memory:
        take it down once per wait episode and read the gate again. When disk is what is short, that teardown is the
        deep one (build cache capped lower), and if disk is still short every unused image goes too; the Maven
        cache volumes are kept either way."""
        if self._stack_ready():
            return True
        if (not self._wait_torn_down and not self.state.get("current")
                and self.host.running_review_units() == 0):
            self._wait_torn_down = True
            self._teardown(deep=self.host.disk_free_gb() < self.cfg["REVIEW_MIN_DISK_GB"])
            if self._stack_ready():
                return True
            if self.host.disk_free_gb() < self.cfg["REVIEW_MIN_DISK_GB"]:
                self._prune_images()
                return self._stack_ready()
        return False

    def _prune_images(self):
        """Disk is still short after the stack is gone: remove every image no container uses (anyone's: they pull
        back). Once per wait, never during a run. Never raises."""
        try:
            if not self.host.prune_unused_images():
                log.warning("unused image prune failed")
        except Exception:  # noqa: BLE001
            log.exception("unused image prune raised")

    def _finish(self, entry, cur, rc):
        try:
            with open(cur["out_path"], encoding="utf-8", errors="replace") as f:
                stdout = f.read()
        except OSError:
            stdout = ""
        kind = review_session.classify(rc, stdout)
        if kind in ("signin", "usage"):
            self.queue.mark(entry.repo, entry.pr, entry.sha, "queued")
            return self._pause(kind)
        if kind in ("failed", "timeout"):
            err = read_err_tail(os.path.join(cur["run_dir"], "session.err"))
            if err:
                log.warning("review of #%d: %s; the unit's stderr ended with:\n%s", entry.pr, kind, err)
            return self._fail(entry, "timeout" if kind == "timeout" else "the run reported an error")
        try:
            result = review_result.load(cur["run_dir"], self.host.uid(self.cfg["REVIEW_USER"]), entry.sha)
        except review_result.BadResult as e:
            return self._fail(entry, "bad result.json (%s)" % e)
        if self._holds_key(cur, result):
            return self._fail(entry, HELD_REASON, permanent=True)
        if result["verdict"] == "blocked" and result["blockers"][0]["title"] == INCOMPLETE_TITLE:
            # the session's own "I could not finish" fallback: never a review, so nothing is posted or offered
            return self._fail(entry, "review could not complete: %s" % " ".join(result["blockers"][0]["detail"].split())[:200])
        try:
            self._publish(entry, cur, result)
        except review_github.GitHubError:
            self._fail(entry, "GitHub error")

    def _key_file(self):
        return self.cfg.get("REVIEW_LLM_KEY_FILE") or os.path.join(self.cfg["REVIEW_STATE_DIR"],
                                                                    self.cfg["REVIEW_OWNER"], "staging-litellm-key")

    def _holds_key(self, cur, result):
        """True when anything this run would publish (review body, every result text, report.md) contains the model
        key. The key is read here, as root, only when its file exists; it is never logged, passed on or notified."""
        try:
            with open(self._key_file(), encoding="utf-8", errors="replace") as f:
                key = f.readline().strip()
        except OSError:
            return False
        if not key:
            return False
        texts = list(_strings(result))
        texts.append(review_result.review_body(result))
        report = self._read_report(cur)
        if report is not None:
            texts.append(report.decode("utf-8", "replace") if isinstance(report, bytes) else str(report))
        needles = {key, "".join(key.split())}
        for t in texts:
            squeezed = "".join(t.split())
            if any(n in t or n in squeezed for n in needles):
                log.warning("review output held: it contained the model key (run %s)", os.path.basename(cur["run_dir"]))
                return True
        return False

    def _read_report(self, cur):
        """out/report.md as the review user's file (bytes), or None."""
        run_dir = cur["run_dir"]
        try:
            uid = self.host.uid(self.cfg["REVIEW_USER"])
            dfd = agent_outbox.open_user_dir(os.path.join(run_dir, "out"), "", uid)
            try:
                return agent_outbox.read_user_file(dfd, "report.md", uid, max_bytes=review_result.MAX_RESULT_BYTES)
            finally:
                os.close(dfd)
        except OSError:
            return None

    def _publish(self, entry, cur, result):
        repo, n, sha = entry.repo, entry.pr, entry.sha
        pr = self.host.gh.pr(repo, n)
        if pr["state"] != "open" or pr["merged"]:
            self.queue.mark(repo, n, sha, "done")
            return
        if pr["head_sha"] != sha:  # the head moved while the reviewer worked: post nothing for the old one
            self.queue.mark(repo, n, sha, "cancelled")
            self.queue.offer(review_queue.Entry(repo, n, pr["head_sha"], "rereview", pr["size"],
                                                requested_by=entry.requested_by, pushed_at=self.now()))
            return
        own = self._is_own(pr)
        # GitHub refuses REQUEST_CHANGES and APPROVE on your own PR: there it is a comment and no approval is offered
        event = "REQUEST_CHANGES" if result["verdict"] == "blocked" and not own else "COMMENT"
        body = review_result.review_body(result)
        with open(os.path.join(cur["run_dir"], "review-body.md"), "w", encoding="utf-8") as f:
            f.write(body)
        link = None   # the posted review's own link for the Chat note; no link line when there is none
        if not self.dry_run:
            existing = self.host.gh.review_at(repo, n, sha)
            if existing is None:
                link = self.host.gh.post_review(repo, n, sha, event, body)
            else:   # already reviewed at this head (a re-run): nothing new is posted, the note points at that one
                link = existing or None
        report_path = self._copy_report(cur, body)
        if not own:
            self.offers.offer(repo, n, sha, [b["title"] for b in result["blockers"]])
        self.queue.mark(repo, n, sha, "done")
        if self.state.pop("resume_notice", None):
            self.host.notify("Reviews resumed.")
            self.state.pop("last_pause_reason", None)
        self.host.notify(review_result.chat_text(entry, pr, result, self.dry_run, own=own, link=link,
                                                 report=report_path))
        if entry.requested_by and not self._is_owner_name(entry.requested_by):
            if self.dry_run:
                text = "(dry run) Dhrutiman's agent finished reviewing #%d; nothing was posted." % n
            else:
                text = "Dhrutiman's agent reviewed #%d: https://github.com/%s/pull/%d" % (n, repo, n)
            self.host.notify_person(entry.requested_by, text)

    def _copy_report(self, cur, body):
        """Put the report and the review text in the owner's home so they can read them (run folders are root's).
        Returns the report's path relative to the owner's home, or None. Never fails the run."""
        run_dir = cur["run_dir"]
        rel_dir = os.path.join(REPORT_CACHE, os.path.basename(run_dir))
        try:
            home, (uid, gid) = self.host.owner_home(), self.host.owner_ids()
            report = self._read_report(cur)
            agent_outbox.write_user_file(home, uid, gid, rel_dir, "review-body.md", body, raw=True)
            if report is None:
                return None
            agent_outbox.write_user_file(home, uid, gid, rel_dir, "report.md", report, raw=True)
            return os.path.join(rel_dir, "report.md")
        except OSError as e:
            log.warning("could not copy the report for %s: %s", os.path.basename(run_dir), e)
            return None

    def _fail(self, entry, reason, permanent=False):
        live = next((e for e in self.queue.entries()
                     if (e.repo, e.pr, e.sha) == (entry.repo, entry.pr, entry.sha) and e.status == "running"), None)
        if live is None:  # already ended some other way: nothing to retry or report
            return
        attempts = live.attempts
        retry = attempts < MAX_ATTEMPTS and not permanent
        log.warning("review of #%d attempt %d failed (%s): %s", entry.pr, attempts,
                    "retrying" if retry else "giving up", reason)
        if retry:
            self.queue.mark(entry.repo, entry.pr, entry.sha, "queued")
            return
        self.queue.mark(entry.repo, entry.pr, entry.sha, "failed")
        self.host.notify("Review of #%d failed: %s" % (entry.pr, reason))
        if live.requested_by:
            self.host.notify_person(live.requested_by, "Dhrutiman's agent could not finish reviewing #%d; "
                                                       "Dhrutiman has been told." % entry.pr)

    # ------------------------------------------------------------------ 4. pause
    def _pause(self, reason):
        # a repeat of the reason already told about is not told again until a run succeeds
        told = self.state.get("last_pause_reason") == reason
        self.state["pause"] = {"reason": reason, "since": self.now(),
                               "retry_at": self.now() + self.cfg["REVIEW_PAUSE_RETRY_SECONDS"], "notified": True}
        self.state["last_pause_reason"] = reason
        self._save_state()
        if not told:
            self.host.notify(PAUSE_TEXT[reason])

    def _lift_pause(self):
        pause = self.state.get("pause")
        if pause and self.now() >= pause["retry_at"]:
            self.state["pause"] = None
            self.state["resume_notice"] = True  # the next successful run says so
            self._save_state()

    # ------------------------------------------------------------------ 5. start
    def _start_next(self):
        if self.state.get("current") or self.state.get("pause") or self.host.running_review_units() > 0:
            return
        entry = self.queue.next_ready(self.cfg["REVIEW_DEBOUNCE_SECONDS"])
        if entry is None:
            return
        if not self.host.gh_ok():
            return self._pause("github")
        if not self.host.jira_ok():
            return self._pause("jira")
        if self._waiting_for_ci(entry):
            return
        if self.stack and entry.repo in review_session.stack_repos(self.cfg) and not self._stack_ready_or_clear():
            return
        self.queue.mark(entry.repo, entry.pr, entry.sha, "running")
        llm = review_session.uses_llm(entry, self.cfg)
        prep_kw = {"voicelog_master": True} if llm else {}
        try:
            run_dir = review_prepare.prepare(entry, self.host.gh, self.host.jira, self.host.run, self.runs_dir,
                                             self.cfg["REVIEW_OWNER"], self.cfg["REVIEW_USER"], **prep_kw)
        except review_prepare.PrepareError as e:
            log.warning("review of #%d: could not prepare inputs: %s", entry.pr, e)
            return self._fail(entry, "could not prepare inputs")
        except review_github.GitHubError as e:
            log.warning("review of #%d: GitHub error while preparing: %s", entry.pr, e)
            return self._fail(entry, "GitHub error")
        except Exception:  # noqa: BLE001 - never leave the entry running
            log.exception("review of #%d: internal error while preparing", entry.pr)
            return self._fail(entry, "internal error")
        llm_off = None
        if llm:
            try:
                started = self.host.start_llm_proxy(run_dir)
            except Exception:  # noqa: BLE001
                log.exception("review of #%d: model proxy start raised", entry.pr)
                started = False
            if not started:   # only Level 2 needs the model: the review still runs and its report says why
                self._stop_proxy()
                why = getattr(self.host, "llm_proxy_permanent_failure", "")
                llm_off = "the model proxy did not start" + (": " + why if why else "")
                log.warning("review of #%d: %s; reviewing without Level 2", entry.pr, llm_off)
        out_path = os.path.join(run_dir, "session.json")
        try:
            argv = (review_session.launch_argv(run_dir, entry, self.cfg, llm_off=llm_off) if llm_off
                    else review_session.launch_argv(run_dir, entry, self.cfg))
            self.handle = self.host.launch(argv, out_path)
        except Exception:  # noqa: BLE001
            log.exception("review of #%d: internal error while starting", entry.pr)
            self.handle = None
            self._stop_proxy()
            return self._fail(entry, "internal error")
        self.current_entry = entry
        self.state["current"] = {"repo": entry.repo, "pr": entry.pr, "sha": entry.sha, "run_dir": run_dir,
                                 "out_path": out_path, "started_at": self.now()}
        self._save_state()

    def _waiting_for_ci(self, entry):
        if self.now() - entry.queued_at >= self.cfg["REVIEW_CI_WAIT_SECONDS"]:
            return False
        try:
            checks = self.host.gh.checks(entry.repo, entry.sha)
        except review_github.GitHubError:
            return False
        return any(c["name"] in REQUIRED_CHECKS and c["state"] in PENDING_STATES for c in checks)
