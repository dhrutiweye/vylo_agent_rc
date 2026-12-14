"""Tests for the PR review runner (review_runner.py): a FakeHost, a clock and canned run outcomes. No network.

  python3 -m unittest tests.test_review_runner     (from the bundle directory)
"""
import json
import logging
import os
import re
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "usr", "local", "lib", "claude-agent"))
import review_config  # noqa: E402
import review_github  # noqa: E402
import review_prepare  # noqa: E402
import review_queue as rq  # noqa: E402
import review_runner as rr  # noqa: E402
import agent_outbox  # noqa: E402

NOW = 1_000_000.0
REPO = "WeyeTech/voiceLog"
SHA = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
SHA2 = "b1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
OK_JSON = json.dumps({"is_error": False, "result": "done"})
SIGNIN_JSON = json.dumps({"is_error": True, "api_error_status": 401, "result": "Invalid API key"})
USAGE_JSON = json.dumps({"is_error": True, "api_error_status": 429, "result": "usage limit"})


def pr_info(sha=SHA, **kw):
    d = {"state": "open", "merged": False, "draft": False, "base": "master", "author": "priyanshu",
         "head_sha": sha, "title": "Add folder rules", "size": 10}
    d.update(kw)
    return d


def result_for(sha, blocked=False):
    return {"sha": sha, "verdict": "blocked" if blocked else "clean", "ran_on_stack": False,
            "not_run_reason": "stack off", "blockers": [{"title": "Race", "detail": "two writers"}] if blocked else [],
            "decisions": [], "suggestions": [],
            "contract": {"breaking": [], "additive": [], "frontend_owner": None},
            "review_body": "looks fine", "report_path": "/x/out/report.md"}


def setUpModule():
    logging.disable(logging.CRITICAL)  # the runner logs its refusals and retries; keep the test output clean


def tearDownModule():
    logging.disable(logging.NOTSET)


class FakeGH:
    def __init__(self):
        self.prs = {}
        self.req = {}
        self.checks_by_sha = {}
        self.reviewed = set()
        self.posted = []
        self.fail = False

    def pr(self, repo, n):
        if self.fail:
            raise review_github.GitHubError("down")
        return dict(self.prs[(repo, n)])

    def requested(self, repo):
        if self.fail:
            raise review_github.GitHubError("down")
        return list(self.req.get(repo, []))

    def checks(self, repo, sha):
        return list(self.checks_by_sha.get(sha, []))

    def has_review_at(self, repo, n, sha):
        return (repo, n, sha) in self.reviewed

    def review_at(self, repo, n, sha):
        return ("https://github.com/%s/pull/%d#pullrequestreview-7" % (repo, n)
                if (repo, n, sha) in self.reviewed else None)

    def post_review(self, repo, n, sha, event, body):
        self.posted.append((repo, n, sha, event, body))


class Handle:
    def __init__(self):
        self.rc = None

    def poll(self):
        return self.rc


class FakeHost:
    def __init__(self):
        self.gh = FakeGH()
        self.jira = None
        self.notes, self.person_notes, self.inbox = [], [], []
        self.launched, self.handles = [], []
        self.stdout = OK_JSON
        self.units = 0
        self.gh_good = self.jira_good = True
        self.home = None
        self.mem, self.disk = 16.0, 100.0
        self.teardowns, self.teardown_ok, self.teardown_raises = [], True, False

    def mem_available_gb(self):
        return self.mem

    def disk_free_gb(self):
        return self.disk

    proxy_ok = True

    def start_llm_proxy(self, run_dir):
        self.proxy_starts = getattr(self, "proxy_starts", []) + [run_dir]
        if getattr(self, "proxy_raises", False):
            raise OSError("docker gone")
        return self.proxy_ok

    llm_proxy_permanent_failure = ""

    def stop_llm_proxy(self):
        self.proxy_stops = getattr(self, "proxy_stops", 0) + 1

    def teardown(self, deep=False):
        self.teardowns.append(1)
        self.teardown_deep = getattr(self, "teardown_deep", []) + [deep]
        if self.teardown_raises:
            raise OSError("docker gone")
        return self.teardown_ok

    def prune_unused_images(self):
        self.prunes = getattr(self, "prunes", 0) + 1
        if getattr(self, "prune_raises", False):
            raise OSError("docker gone")
        self.disk += getattr(self, "prune_frees", 0.0)
        return True

    def owner_home(self):
        return self.home

    def owner_ids(self):
        return os.getuid(), os.getgid()

    def run(self, argv, stdin=None):
        return 0, ""

    def notify(self, text):
        self.notes.append(text)

    def notify_person(self, name, text):
        self.person_notes.append((name, text))

    def read_inbox(self):
        out, self.inbox = self.inbox, []
        return out

    def launch(self, argv, out_path):
        h = Handle()
        with open(out_path, "w") as f:
            f.write(self.stdout)
        self.launched.append((argv, out_path))
        self.handles.append(h)
        return h

    def running_review_units(self):
        return self.units

    def uid(self, user):
        return os.getuid()

    def gh_ok(self):
        return self.gh_good

    def jira_ok(self):
        return self.jira_good


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.t = [NOW]
        self.host = FakeHost()
        self.host.home = os.path.join(self.tmp.name, "ownerhome")
        os.makedirs(self.host.home)
        self.report = None
        self.cfg = review_config.load(os.path.join(self.tmp.name, "none.env"))
        self.cfg.update(REVIEW_STATE_DIR=self.tmp.name, REVIEW_DRY_RUN=False)
        self.blocked = False
        self.result = None
        self.body_blocked = False
        p = mock.patch.object(review_prepare, "prepare", self.fake_prepare)
        p.start(); self.addCleanup(p.stop)
        self.runner = self.make_runner()

    def fake_prepare(self, entry, gh, jira, run, root, owner, review_user, **kw):
        self.prepare_kw = getattr(self, "prepare_kw", []) + [kw]
        d = os.path.join(root, "r-%d-%s" % (entry.pr, entry.sha[:7]))
        os.makedirs(os.path.join(d, "out"), exist_ok=True)
        os.makedirs(os.path.join(d, "in", "src"), exist_ok=True)
        with open(os.path.join(d, "in", "src", "x.java"), "w") as f:
            f.write("code")
        with open(os.path.join(d, "out", "result.json"), "w") as f:
            json.dump(self.result or result_for(entry.sha, self.blocked), f)
        if self.report is not None:
            with open(os.path.join(d, "out", "report.md"), "w") as f:
                f.write(self.report)
        if self.body_blocked:
            os.makedirs(os.path.join(d, "review-body.md"), exist_ok=True)
        return d

    def make_runner(self, host=None):
        return rr.Runner(host or self.host, self.cfg, now=lambda: self.t[0])

    def want(self, pr=1, sha=SHA, size=10, **kw):
        """GitHub lists #pr as review-requested at sha."""
        self.host.gh.prs[(REPO, pr)] = pr_info(sha, size=size, **kw)
        self.host.gh.req.setdefault(REPO, []).append(
            {"number": pr, "head_sha": sha, "author": "priyanshu", "draft": False, "base": "master",
             "size": size, "title": "t"})

    def finish(self, rc=0, i=-1):
        self.host.handles[i].rc = rc

    def entries(self):
        return [(e.pr, e.sha, e.status) for e in self.runner.queue.entries()]

    def state(self):
        with open(os.path.join(self.tmp.name, self.cfg["REVIEW_OWNER"], "runner.json")) as f:
            return json.load(f)


class TestStack(Base):
    def setUp(self):
        super().setUp()
        self.cfg.update(REVIEW_STACK=True, REVIEW_MIN_MEM_GB=6, REVIEW_MIN_DISK_GB=10)
        self.host.teardowns.clear()
        self.runner = self.make_runner()   # reads REVIEW_STACK at construction
        self.host.teardowns.clear()

    def test_waits_while_memory_below_gate_then_starts(self):
        self.want(1)
        self.host.mem = 3.0
        self.runner.tick(); self.runner.tick()
        self.assertEqual(self.host.launched, [])
        self.assertEqual(self.entries(), [(1, SHA, "queued")])
        self.assertEqual(self.host.notes, [])
        self.assertEqual(self.host.person_notes, [])
        self.host.mem = 7.0
        self.runner.tick()
        self.assertEqual(len(self.host.launched), 1)
        self.assertEqual(self.entries()[0][2], "running")

    def test_waits_while_disk_below_gate_then_starts(self):
        self.want(1)
        self.host.disk = 4.0
        self.runner.tick()
        self.assertEqual(self.host.launched, [])
        self.assertEqual(self.entries(), [(1, SHA, "queued")])
        self.host.disk = 10.0
        self.runner.tick()
        self.assertEqual(len(self.host.launched), 1)

    def test_wait_is_logged_once_not_every_tick(self):
        self.want(1)
        self.host.mem = 2.0
        logging.disable(logging.NOTSET)
        try:
            with self.assertLogs("claude-review-runner", level="INFO") as cm:
                for _ in range(4):
                    self.runner.tick()
        finally:
            logging.disable(logging.CRITICAL)
        waits = [m for m in cm.output if "waiting for memory/disk" in m]
        self.assertEqual(len(waits), 1)
        self.assertIn("2.0 GB < 6 GB", waits[0])

    def test_gate_fail_tears_down_a_leftover_stack_once_then_starts(self):
        self.want(1)
        self.host.mem = 3.0
        def freed():
            self.host.teardowns.append(1); self.host.mem = 9.0; return True
        self.host.teardown = freed
        self.runner.tick()
        self.assertEqual(len(self.host.teardowns), 1)
        self.assertEqual(len(self.host.launched), 1)

    def test_gate_short_of_disk_asks_for_the_deep_clean(self):
        self.host.teardown_deep = []   # the start-up teardown is not this test's
        self.want(1)
        self.host.disk = 4.0
        self.runner.tick()
        self.assertEqual(self.host.teardown_deep, [True])
        self.assertEqual(self.host.launched, [])

    def test_gate_short_of_disk_prunes_unused_images_then_starts(self):
        # 11 Dec: images a colleague's tests pulled held disk at 7.2 GB, and the stack teardown frees none of them.
        self.want(1)
        self.host.disk, self.host.prune_frees = 7.2, 9.0
        self.runner.tick()
        self.assertEqual(self.host.prunes, 1)
        self.assertEqual(len(self.host.launched), 1)

    def test_gate_short_of_memory_only_never_prunes_images(self):
        self.want(1)
        self.host.mem = 3.0
        for _ in range(3):
            self.runner.tick()
        self.assertEqual(getattr(self.host, "prunes", 0), 0)

    def test_gate_prunes_images_once_per_wait(self):
        self.want(1)
        self.host.disk = 4.0
        for _ in range(4):
            self.runner.tick()
        self.assertEqual(self.host.prunes, 1)
        self.assertEqual(self.host.launched, [])

    def test_image_prune_that_raises_leaves_the_runner_waiting(self):
        self.want(1)
        self.host.disk, self.host.prune_raises = 4.0, True
        self.runner.tick()
        self.runner.tick()
        self.assertEqual(self.host.launched, [])
        self.assertEqual(self.entries(), [(1, SHA, "queued")])

    def test_gate_short_of_memory_only_asks_for_the_normal_clean(self):
        self.host.teardown_deep = []   # the start-up teardown is not this test's
        self.want(1)
        self.host.mem = 3.0
        self.runner.tick()
        self.assertEqual(self.host.teardown_deep, [False])

    def test_teardown_after_a_run_is_the_normal_clean(self):
        self.host.teardown_deep = []   # the start-up teardown is not this test's
        self.want(1)
        self.runner.tick()
        self.finish(); self.runner.tick()
        self.assertEqual(self.host.teardown_deep, [False])

    def test_gate_keeps_failing_tears_down_only_once_per_wait(self):
        self.want(1)
        self.host.mem = 3.0
        for _ in range(4):
            self.runner.tick()
        self.assertEqual(len(self.host.teardowns), 1)
        self.assertEqual(self.host.launched, [])
        self.host.mem = 9.0
        self.runner.tick()                      # passes: the episode ends
        self.assertEqual(len(self.host.launched), 1)

    def test_gate_fail_with_a_unit_running_does_not_tear_down(self):
        self.want(1)
        self.host.mem = 3.0
        self.host.units = 1
        for _ in range(3):
            self.runner.tick()
        self.assertEqual(self.host.teardowns, [])

    def test_stack_off_skips_gate(self):
        self.cfg["REVIEW_STACK"] = False
        self.runner = self.make_runner()
        self.want(1)
        self.host.mem, self.host.disk = 0.1, 0.1
        self.runner.tick()
        self.assertEqual(len(self.host.launched), 1)
        self.finish(); self.runner.tick()
        self.assertEqual(self.host.teardowns, [])

    def test_teardown_runs_after_ok_failed_and_timeout(self):
        for i, (rc, out) in enumerate(((0, OK_JSON), (1, "garbage"), (124, ""))):
            host = self.host
            host.teardowns.clear()
            host.stdout = out
            pr = i + 1
            self.t[0] += 2000   # past the poll interval, so GitHub is asked again
            self.want(pr)
            self.runner.tick()
            self.finish(rc)
            self.runner.tick()
            self.assertEqual(len(host.teardowns), 1, "teardown after rc=%s" % rc)

    def test_teardown_runs_after_a_pause(self):
        self.want(1)
        self.host.stdout = SIGNIN_JSON
        self.runner.tick(); self.finish(1); self.runner.tick()
        self.assertEqual(len(self.host.teardowns), 1)

    def test_teardown_runs_on_the_exception_path(self):
        self.want(1)
        self.runner.tick()
        self.finish()
        with mock.patch.object(rr.review_result, "load", side_effect=RuntimeError("boom")):
            self.runner.tick()
        self.assertEqual(len(self.host.teardowns), 1)
        self.assertEqual(len(self.host.launched), 2)  # internal error: retried at once, as before

    def test_failed_teardown_changes_no_outcome(self):
        self.want(1)
        self.host.teardown_ok = False
        self.runner.tick(); self.finish(); self.runner.tick()
        self.assertEqual(self.entries()[0][2], "done")
        self.host.teardown_raises = True
        self.t[0] += 2000
        self.want(2)
        self.runner.tick(); self.finish(); self.runner.tick()
        self.assertEqual(sorted(s for _, _, s in self.entries()), ["done", "done"])

    def test_teardown_runs_before_inputs_are_removed(self):
        self.want(1)
        self.runner.tick()
        run_dir = self.state()["current"]["run_dir"]
        seen = []
        self.host.teardown = lambda: seen.append(os.path.isdir(os.path.join(run_dir, "in"))) or True
        self.finish(); self.runner.tick()
        self.assertEqual(seen, [True])
        self.assertFalse(os.path.isdir(os.path.join(run_dir, "in")))

    def test_startup_teardown_only_when_no_unit_is_running(self):
        h1 = FakeHost(); h1.units = 0
        self.make_runner(h1)
        self.assertEqual(len(h1.teardowns), 1)
        h2 = FakeHost(); h2.units = 1
        self.make_runner(h2)
        self.assertEqual(h2.teardowns, [])

    def test_startup_teardown_skipped_when_stack_off(self):
        self.cfg["REVIEW_STACK"] = False
        h = FakeHost()
        self.make_runner(h)
        self.assertEqual(h.teardowns, [])

    def test_startup_teardown_failure_does_not_stop_the_runner(self):
        h = FakeHost(); h.teardown_raises = True
        self.make_runner(h)


class TestKeyNeverPublished(Base):
    KEY = "sk-fake-gateway-key-0123456789abcdef"

    def setUp(self):
        super().setUp()
        self.key_path = os.path.join(self.tmp.name, "staging-litellm-key")
        with open(self.key_path, "w") as f:
            f.write(self.KEY + "\n")
        self.cfg["REVIEW_LLM_KEY_FILE"] = self.key_path
        self.runner = self.make_runner()
        self.want(1)

    def run_once(self):
        self.runner.tick(); self.finish(); self.runner.tick()

    def assert_held(self):
        self.assertEqual(self.host.gh.posted, [])
        self.assertEqual(self.entries()[0][2], "failed")
        self.assertEqual(self.host.notes, ["Review of #1 failed: output held: it contained the model key"])
        self.assertEqual(self.host.person_notes, [])
        for t in self.host.notes:
            self.assertNotIn(self.KEY, t)
        self.assertFalse(os.path.exists(os.path.join(self.host.home, ".cache", "pr-reviews")))

    def test_key_in_body_holds_the_run(self):
        self.result = result_for(SHA)
        self.result["review_body"] = "debug: " + self.KEY
        self.run_once()
        self.assert_held()

    def test_key_in_a_blocker_holds_the_run(self):
        self.result = result_for(SHA, blocked=True)
        self.result["blockers"][0]["detail"] = "key is " + self.KEY
        self.run_once()
        self.assert_held()

    def test_key_in_report_holds_the_run(self):
        self.report = "# Report\n" + self.KEY
        self.run_once()
        self.assert_held()

    def test_key_with_whitespace_inside_holds_the_run(self):
        self.result = result_for(SHA)
        self.result["review_body"] = self.KEY[:10] + "\n  " + self.KEY[10:]
        self.run_once()
        self.assert_held()

    def test_clean_body_still_posts(self):
        self.report = "# Report\nall fine"
        self.run_once()
        self.assertEqual(self.host.gh.posted, [(REPO, 1, SHA, "COMMENT", "looks fine")])
        self.assertEqual(self.entries()[0][2], "done")

    def test_no_key_file_means_no_check(self):
        os.remove(self.key_path)
        self.result = result_for(SHA)
        self.result["review_body"] = self.KEY
        self.run_once()
        self.assertEqual(len(self.host.gh.posted), 1)


class TestRuns(Base):
    def test_one_run_at_a_time(self):
        self.want(1); self.want(2)
        self.runner.tick()
        self.runner.tick()
        self.assertEqual(len(self.host.launched), 1)
        self.finish()
        self.runner.tick()                      # run 1 ends, run 2 starts
        self.assertEqual(len(self.host.launched), 2)
        self.assertEqual(sorted(s for _, _, s in self.entries()), ["done", "running"])

    def test_running_unit_left_after_restart_blocks_a_new_start(self):
        self.want(1)
        self.runner.tick()
        self.assertEqual(len(self.host.launched), 1)
        host2 = FakeHost(); host2.gh = self.host.gh; host2.units = 1
        r2 = self.make_runner(host2)
        self.assertEqual(self.entries(), [(1, SHA, "queued")])
        self.assertIsNone(self.state()["current"])
        r2.tick()
        self.assertEqual(host2.launched, [])
        host2.units = 0
        r2.tick()
        self.assertEqual(len(host2.launched), 1)

    def test_restart_requeues_running(self):
        self.want(1)
        self.runner.tick()
        self.assertEqual(self.entries()[0][2], "running")
        self.make_runner(FakeHost())
        self.assertEqual(self.entries()[0][2], "queued")
        self.assertIsNone(self.state()["current"])

    def test_clean_posts_comment_and_offers_approval(self):
        self.want(1)
        self.runner.tick(); self.finish(); self.runner.tick()
        self.assertEqual(self.host.gh.posted, [(REPO, 1, SHA, "COMMENT", "looks fine")])
        self.assertEqual(self.entries()[0][2], "done")
        self.assertIn("Clean at", self.host.notes[-1])
        self.assertNotIn("[dry run]", self.host.notes[-1])
        self.assertIn("%s#1" % REPO, self.runner.offers._load())
        run_dir = self.state()["current"]
        self.assertIsNone(run_dir)

    def test_blocked_posts_request_changes_and_blocked_copy(self):
        self.blocked = True
        self.want(1)
        self.runner.tick(); self.finish(); self.runner.tick()
        self.assertEqual(self.host.gh.posted[0][3], "REQUEST_CHANGES")
        self.assertIn("Changes requested", self.host.notes[-1])
        self.assertEqual(self.runner.offers._load()["%s#1" % REPO]["blockers"], ["Race"])

    def test_chat_note_links_the_posted_review(self):
        real = self.host.gh.post_review
        url = "https://github.com/%s/pull/1#pullrequestreview-42" % REPO
        def post(*a):
            real(*a)
            return url
        self.host.gh.post_review = post
        self.want(1)
        self.runner.tick(); self.finish(); self.runner.tick()
        self.assertTrue(self.host.notes[-1].endswith("[Full review](%s)" % url))

    def test_chat_note_links_the_existing_review_when_it_was_already_there(self):
        self.host.gh.review_at = lambda *a: "https://github.com/%s/pull/1#pullrequestreview-5" % REPO
        self.want(1)
        self.runner.tick(); self.finish(); self.runner.tick()
        self.assertEqual(self.host.gh.posted, [])
        self.assertTrue(self.host.notes[-1].endswith("[Full review](https://github.com/%s/pull/1#pullrequestreview-5)" % REPO))

    def test_chat_note_has_no_link_when_github_gives_none(self):
        self.host.gh.review_at = lambda *a: ""
        self.want(1)
        self.runner.tick(); self.finish(); self.runner.tick()
        self.assertEqual(self.host.gh.posted, [])
        self.assertNotIn("Full review", self.host.notes[-1])

    def test_dry_run_note_has_no_link(self):
        self.cfg["REVIEW_DRY_RUN"] = True
        self.runner = self.make_runner()
        self.want(1)
        self.runner.tick(); self.finish(); self.runner.tick()
        self.assertEqual(self.host.gh.posted, [])
        self.assertNotIn("github.com", self.host.notes[-1])

    def test_review_body_is_written_by_root_outside_out(self):
        self.want(1)
        self.runner.tick()
        run_dir = self.state()["current"]["run_dir"]
        self.finish(); self.runner.tick()
        with open(os.path.join(run_dir, "review-body.md")) as f:
            self.assertEqual(f.read(), "looks fine")
        self.assertFalse(os.path.exists(os.path.join(run_dir, "out", "review-body.md")))
        self.assertEqual(self.host.launched[0][1], os.path.join(run_dir, "session.json"))

    def test_head_moved_after_run_posts_nothing_and_requeues(self):
        self.want(1)
        self.runner.tick()
        self.host.gh.prs[(REPO, 1)] = pr_info(SHA2)
        self.finish(); self.runner.tick()
        self.assertEqual(self.host.gh.posted, [])
        self.assertEqual(self.host.notes, [])
        self.assertEqual(self.entries(), [(1, SHA, "cancelled"), (1, SHA2, "queued")])
        e = self.runner.queue.entries()[1]
        self.assertEqual((e.source, e.pushed_at), ("rereview", NOW))

    def test_head_moved_keeps_the_requester(self):
        self.host.gh.prs[(REPO, 7)] = pr_info()
        self.host.inbox.append({"kind": "review", "repo": REPO, "pr": 7, "from": "Priyanshu"})
        self.runner.tick()
        self.host.gh.prs[(REPO, 7)] = pr_info(SHA2)
        self.finish(); self.runner.tick()
        self.assertEqual(self.runner.queue.entries()[1].requested_by, "Priyanshu")

    def test_pr_closed_during_run_is_done_quietly(self):
        self.want(1)
        self.runner.tick()
        self.host.gh.prs[(REPO, 1)] = pr_info(SHA, state="closed")
        self.finish(); self.runner.tick()
        self.assertEqual((self.host.gh.posted, self.host.notes), ([], []))
        self.assertEqual(self.entries()[0][2], "done")

    def test_existing_review_at_sha_is_not_posted_again(self):
        self.want(1)
        self.host.gh.reviewed.add((REPO, 1, SHA))
        self.runner.tick(); self.finish(); self.runner.tick()
        self.assertEqual(self.host.gh.posted, [])
        self.assertEqual(self.entries()[0][2], "done")
        self.assertEqual(len(self.host.notes), 1)

    def test_dry_run_posts_nothing_and_prefixes_chat(self):
        self.cfg["REVIEW_DRY_RUN"] = True
        self.runner = self.make_runner()
        self.want(1)
        self.runner.tick(); self.finish(); self.runner.tick()
        self.assertEqual(self.host.gh.posted, [])
        self.assertTrue(self.host.notes[-1].startswith("[dry run] "))
        self.assertEqual(self.entries()[0][2], "done")

    def test_post_failure_is_a_failed_attempt(self):
        self.want(1)
        self.host.gh.post_review = mock.Mock(side_effect=review_github.GitHubError("x"))
        self.runner.tick(); self.finish(); self.runner.tick()
        self.assertEqual(self.host.notes, [])
        self.assertEqual(self.entries()[0][2], "running")  # retried at once: attempt 2 started


class TestStalls(Base):
    def two(self):
        self.want(1); self.want(2)

    def test_launch_error_is_retried_then_failed_and_queue_moves_on(self):
        self.two()
        real = self.host.launch
        calls = []

        def launch(argv, out_path):
            calls.append(out_path)
            if len(calls) <= 2:
                raise OSError("no fork")
            return real(argv, out_path)
        self.host.launch = launch
        self.runner.tick(); self.runner.tick()
        self.assertEqual(self.entries()[0][2], "failed")
        self.assertIn("internal error", self.host.notes[-1])
        self.runner.tick()
        self.assertEqual(self.entries()[1][2], "running")

    def test_post_error_is_retried_then_failed_and_queue_moves_on(self):
        self.two()
        self.body_blocked = True                # review-body.md cannot be written
        self.runner.tick(); self.finish(); self.runner.tick()
        self.finish(); self.runner.tick()
        self.assertEqual(self.entries()[0][2], "failed")
        self.assertIn("internal error", self.host.notes[-1])
        self.body_blocked = False
        self.runner.tick()
        self.assertEqual(self.entries()[1][2], "running")


class TestRunFolders(Base):
    def test_inputs_are_removed_when_a_run_ends_but_out_stays(self):
        self.want(1)
        self.runner.tick()
        run_dir = self.state()["current"]["run_dir"]
        self.assertTrue(os.path.isdir(os.path.join(run_dir, "in", "src")))
        self.finish(); self.runner.tick()
        self.assertFalse(os.path.exists(os.path.join(run_dir, "in")))
        for keep in ("out/result.json", "review-body.md", "session.json"):
            self.assertTrue(os.path.exists(os.path.join(run_dir, keep)), keep)

    def test_pruned_entries_lose_their_whole_run_folder(self):
        q = self.runner.queue
        q.offer(rq.Entry(REPO, 9, SHA, "github", 1)); q.mark(REPO, 9, SHA, "running"); q.mark(REPO, 9, SHA, "done")
        mine = os.path.join(self.runner.runs_dir, "voiceLog-9-" + SHA[:7])
        other = os.path.join(self.runner.runs_dir, "voiceLog-10-" + SHA[:7])
        for d in (mine, other):
            os.makedirs(os.path.join(d, "out"))
        self.t[0] += 31 * 86400
        self.make_runner()
        self.assertFalse(os.path.exists(mine))
        self.assertTrue(os.path.exists(other))

    def test_prune_does_not_follow_a_symlinked_run_folder(self):
        target = os.path.join(self.tmp.name, "precious"); os.makedirs(target)
        q = self.runner.queue
        q.offer(rq.Entry(REPO, 9, SHA, "github", 1)); q.mark(REPO, 9, SHA, "running"); q.mark(REPO, 9, SHA, "done")
        os.symlink(target, os.path.join(self.runner.runs_dir, "voiceLog-9-" + SHA[:7]))
        self.t[0] += 31 * 86400
        self.make_runner()
        self.assertTrue(os.path.isdir(target))


def incomplete_result(sha, detail="The diff was too large.\nSecond line"):
    r = result_for(sha, blocked=True)
    r["blockers"] = [{"title": rr.INCOMPLETE_TITLE, "detail": detail}]
    return r


class TestIncompleteReview(Base):
    def test_fallback_json_in_unattended_md_uses_the_constant(self):
        path = os.path.join(HERE, "..", "usr", "local", "share", "claude-agent", "review", "UNATTENDED.md")
        text = open(path).read()
        blocks = [b for b in re.findall(r"```json\n(.*?)```", text, re.S) if "could not complete" in b]
        self.assertEqual(len(blocks), 1)
        self.assertEqual(json.loads(blocks[0])["blockers"][0]["title"], rr.INCOMPLETE_TITLE)

    def test_incomplete_result_posts_nothing_is_retried_once_then_reported(self):
        self.result = incomplete_result(SHA)
        self.want(1)
        self.runner.tick(); self.finish(); self.runner.tick()
        self.assertEqual(self.host.gh.posted, [])
        self.assertEqual(self.runner.offers._load(), {})
        self.assertEqual(self.entries()[0][2], "running")       # attempt 2 started
        self.finish(); self.runner.tick()
        self.assertEqual(self.host.gh.posted, [])
        self.assertEqual(self.entries()[0][2], "failed")
        self.assertIn("review could not complete: The diff was too large. Second line", self.host.notes[-1])
        self.assertEqual(self.runner.offers._load(), {})

    def test_dry_run_offers_nothing_either(self):
        self.cfg["REVIEW_DRY_RUN"] = True
        self.runner = self.make_runner()
        self.result = incomplete_result(SHA)
        self.want(1)
        self.runner.tick(); self.finish(); self.runner.tick()
        self.finish(); self.runner.tick()
        self.assertEqual(self.runner.offers._load(), {})
        self.assertFalse(any("clean at" in n or "request changes" in n for n in self.host.notes))
        self.assertEqual(self.entries()[0][2], "failed")


class TestRequesterToldOnFailure(Base):
    def test_requester_is_told_when_the_entry_finally_fails(self):
        self.host.gh.prs[(REPO, 7)] = pr_info()
        self.host.inbox.append({"kind": "review", "repo": REPO, "pr": 7, "from": "Priyanshu"})
        self.host.person_notes.clear()
        self.result = incomplete_result(SHA)
        self.runner.tick()
        queued = len(self.host.person_notes)
        self.finish(); self.runner.tick()               # attempt 1 fails, retried: nobody told yet
        self.assertEqual(len(self.host.person_notes), queued)
        self.finish(); self.runner.tick()
        self.assertEqual(self.host.person_notes[-1],
                         ("Priyanshu", "Dhrutiman's agent could not finish reviewing #7; Dhrutiman has been told."))

    def test_no_requester_no_person_message(self):
        self.result = incomplete_result(SHA)
        self.want(1)
        self.runner.tick(); self.finish(); self.runner.tick(); self.finish(); self.runner.tick()
        self.assertEqual(self.host.person_notes, [])


class TestReportAccess(Base):
    def cache_dir(self):
        return os.path.join(self.host.home, ".cache", "pr-reviews", "r-1-" + SHA[:7])

    def go(self):
        self.want(1)
        self.runner.tick(); self.finish(); self.runner.tick()

    def test_report_and_body_are_copied_to_the_owner_after_an_ok_run(self):
        self.report = "# Report\nall the detail"
        self.go()
        d = self.cache_dir()
        with open(os.path.join(d, "report.md")) as f:
            self.assertEqual(f.read(), "# Report\nall the detail")
        with open(os.path.join(d, "review-body.md")) as f:
            self.assertEqual(f.read(), "looks fine")
        self.assertEqual(os.stat(os.path.join(d, "report.md")).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(os.path.join(d, "report.md")).st_uid, os.getuid())

    def test_copied_in_dry_run_too(self):
        self.cfg["REVIEW_DRY_RUN"] = True
        self.runner = self.make_runner()
        self.report = "r"
        self.go()
        self.assertTrue(os.path.exists(os.path.join(self.cache_dir(), "report.md")))

    def test_symlinked_report_is_not_read(self):
        secret = os.path.join(self.tmp.name, "secret.txt")
        with open(secret, "w") as f:
            f.write("TOPSECRET")
        self.want(1)
        self.runner.tick()
        run_dir = self.state()["current"]["run_dir"]
        os.symlink(secret, os.path.join(run_dir, "out", "report.md"))
        self.finish(); self.runner.tick()
        self.assertFalse(os.path.exists(os.path.join(self.cache_dir(), "report.md")))
        self.assertEqual(self.entries()[0][2], "done")     # the review itself still went out
        self.assertNotIn("Report:", self.host.notes[-1])

    def test_chat_text_carries_the_path_above_the_link(self):
        self.report = "x"
        self.go()
        note = self.host.notes[-1]
        self.assertIn("\n\nReport: ~/.cache/pr-reviews/r-1-%s/report.md  \n" % SHA[:7], note)
        self.assertEqual(len([n for n in self.host.notes if "Report:" in n]), 1)   # one message, not two

    def test_tail_is_the_last_20_lines_of_at_most_1mb(self):
        p = os.path.join(self.tmp.name, "session.err")
        with open(p, "w") as f:
            f.write("".join("line %d\n" % i for i in range(100000)))
        t = rr.read_err_tail(p)
        self.assertEqual(t.splitlines()[-1], "line 99999")
        self.assertEqual(len(t.splitlines()), 20)
        self.assertEqual(rr.read_err_tail(os.path.join(self.tmp.name, "none")), "")

    def test_failed_run_logs_the_tail_only(self):
        self.want(1)
        self.runner.tick()
        run_dir = self.state()["current"]["run_dir"]
        with open(os.path.join(run_dir, "session.err"), "w") as f:
            f.write("boom\n")
        with open(os.path.join(run_dir, "session.json"), "w") as f:
            f.write(json.dumps({"is_error": True, "result": "x"}))
        with mock.patch.object(rr.log, "warning") as w:
            self.finish(rc=1); self.runner.tick()
        self.assertTrue(any("boom" in " ".join(map(str, c.args)) for c in w.call_args_list))
        self.assertFalse(any("boom" in n for n in self.host.notes))


class TestLaunchKeepsStderr(unittest.TestCase):
    def test_stderr_goes_to_session_err_beside_the_output(self):
        import importlib.machinery
        import importlib.util
        path = os.path.join(HERE, "..", "usr", "local", "bin", "claude-review-runner")
        loader = importlib.machinery.SourceFileLoader("claude_review_runner_bin2", path)
        mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(mod)
        host = object.__new__(mod.SystemHost)
        with tempfile.TemporaryDirectory() as d:
            h = host.launch(["sh", "-c", "echo out; echo oops >&2", "--unit", "u"], os.path.join(d, "session.json"))
            h.wait()
            with open(os.path.join(d, "session.err")) as f:
                self.assertEqual(f.read(), "oops\n")
            self.assertEqual(os.stat(os.path.join(d, "session.err")).st_mode & 0o777, 0o600)


class TestUnitsAndInbox(unittest.TestCase):
    LIST = ("claude-review-runner.service loaded active running Vylo PR review runner\n"
            "claude-review-dhrutiman-review.749.1700000000.service loaded active running run\n"
            "claude-job-priya.x.1.service loaded active running job\n"
            "claude-review-other-user.5.1.service loaded active running run\n")

    def test_only_run_units_of_the_review_user_count(self):
        self.assertEqual(rr.count_review_units(self.LIST, "dhrutiman-review"), 1)
        self.assertEqual(rr.count_review_units(self.LIST.split("\n", 1)[0], "dhrutiman-review"), 0)
        self.assertEqual(rr.count_review_units("", "dhrutiman-review"), 0)

    def test_systemctl_failure_means_busy(self):
        def run(argv, **kw):
            return mock.Mock(returncode=1, stdout="")
        self.assertGreater(rr.running_review_units("dhrutiman-review", run=run), 0)
        self.assertGreater(rr.running_review_units("u", run=mock.Mock(side_effect=OSError())), 0)

    def test_systemctl_output_is_counted_and_asks_for_deactivating(self):
        seen = []

        def run(argv, **kw):
            seen.append(argv)
            return mock.Mock(returncode=0, stdout=self.LIST)
        self.assertEqual(rr.running_review_units("dhrutiman-review", run=run), 1)
        self.assertIn("--state=active,activating,deactivating", seen[0])

    def test_inbox_reads_small_files_and_drops_links_and_big_files(self):
        with tempfile.TemporaryDirectory() as d:
            secret = os.path.join(d, "secret.txt")
            with open(secret, "w") as f:
                f.write('{"kind": "approve", "text": "x"}')
            with open(os.path.join(d, "a.json"), "w") as f:
                f.write('{"kind": "review"}')
            os.symlink(secret, os.path.join(d, "b.json"))
            with open(os.path.join(d, "c.json"), "w") as f:
                f.write(" " * (rr.MAX_INBOX_BYTES + 1))
            with open(os.path.join(d, "d.json"), "w") as f:
                f.write("not json")
            os.mkdir(os.path.join(d, "e.json"))
            self.assertEqual(rr.read_inbox_dir(d), [{"kind": "review"}])
            self.assertEqual(sorted(os.listdir(d)), ["e.json", "secret.txt"])


class TestFailures(Base):
    def test_every_failed_attempt_is_logged_with_its_reason(self):
        self.want(1)

        def no_result(entry, gh, jira, run, root, owner, review_user, **kw):
            d = os.path.join(root, "r-%d" % entry.pr)
            os.makedirs(os.path.join(d, "out"), exist_ok=True)
            return d
        logging.disable(logging.NOTSET)
        self.addCleanup(logging.disable, logging.CRITICAL)
        with mock.patch.object(review_prepare, "prepare", no_result):
            with self.assertLogs("claude-review-runner", level="WARNING") as cm:
                self.runner.tick(); self.finish(); self.runner.tick()
                self.finish(i=-1); self.runner.tick()
        lines = [r.getMessage() for r in cm.records if "attempt" in r.getMessage()]
        self.assertEqual(len(lines), 2)
        self.assertIn("#1 attempt 1 failed (retrying): bad result.json", lines[0])
        self.assertIn("#1 attempt 2 failed (giving up): bad result.json", lines[1])

    def test_bad_result_retried_once_then_reported(self):
        self.want(1)
        self.fake_prepare_orig = self.fake_prepare

        def no_result(entry, gh, jira, run, root, owner, review_user, **kw):
            d = os.path.join(root, "r-%d" % entry.pr)
            os.makedirs(os.path.join(d, "out"), exist_ok=True)
            return d
        with mock.patch.object(review_prepare, "prepare", no_result):
            self.runner.tick(); self.finish(); self.runner.tick()   # attempt 1 fails, attempt 2 starts
            self.assertEqual(self.host.notes, [])
            self.assertEqual(len(self.host.launched), 2)
            self.finish(i=-1); self.runner.tick()
        self.assertEqual(len(self.host.launched), 2)
        self.assertEqual(self.entries()[0][2], "failed")
        self.assertEqual(len(self.host.notes), 1)
        self.assertIn("Review of #1 failed", self.host.notes[0])
        self.assertIn("result.json", self.host.notes[0])

    def test_timeout_retried_once_then_reported(self):
        self.want(1)
        self.runner.tick(); self.finish(rc=124); self.runner.tick()
        self.assertEqual(len(self.host.launched), 2)
        self.finish(rc=124); self.runner.tick()
        self.assertEqual(self.entries()[0][2], "failed")
        self.assertIn("timeout", self.host.notes[-1])

    def test_unparseable_output_is_failed(self):
        self.want(1)
        self.host.stdout = "garbage"
        self.runner.tick(); self.finish(rc=1); self.runner.tick()
        self.finish(rc=1); self.runner.tick()
        self.assertEqual(self.entries()[0][2], "failed")

    def test_prepare_error_counts_as_an_attempt(self):
        self.want(1)
        with mock.patch.object(review_prepare, "prepare", side_effect=review_prepare.PrepareError("no")):
            self.runner.tick(); self.runner.tick()
        self.assertEqual(self.entries()[0][2], "failed")
        self.assertIn("could not prepare", self.host.notes[-1])
        self.assertEqual(self.host.launched, [])


class TestPause(Base):
    def test_signin_pauses_queue_and_notifies_once(self):
        self.want(1)
        self.host.stdout = SIGNIN_JSON
        self.runner.tick(); self.finish(rc=1); self.runner.tick()
        self.assertEqual(len(self.host.notes), 1)
        self.assertIn("Claude token was refused", self.host.notes[0])
        self.assertEqual(self.entries()[0][2], "queued")
        self.assertEqual(self.state()["pause"]["reason"], "signin")
        self.t[0] += 60
        self.runner.tick(); self.runner.tick()
        self.assertEqual(len(self.host.launched), 1)
        self.assertEqual(len(self.host.notes), 1)

    def test_usage_message(self):
        self.want(1)
        self.host.stdout = USAGE_JSON
        self.runner.tick(); self.finish(rc=1); self.runner.tick()
        self.assertIn("usage limit", self.host.notes[0])

    def test_pause_lifts_after_retry_at_and_resumed_is_sent_once(self):
        self.want(1); self.want(2)
        self.host.stdout = SIGNIN_JSON
        self.runner.tick(); self.finish(rc=1); self.runner.tick()
        self.t[0] += self.cfg["REVIEW_PAUSE_RETRY_SECONDS"]
        self.host.stdout = OK_JSON
        self.runner.tick()
        self.assertEqual(len(self.host.launched), 2)
        self.assertIsNone(self.state()["pause"])
        self.finish(); self.runner.tick()
        self.assertEqual(self.host.notes.count("Reviews resumed."), 1)
        self.finish(); self.runner.tick(); self.finish(); self.runner.tick()
        self.assertEqual(self.host.notes.count("Reviews resumed."), 1)

    def test_failed_token_check_pauses_and_notifies_once(self):
        self.want(1)
        self.host.gh_good = False
        self.runner.tick(); self.runner.tick()
        self.assertEqual(self.host.launched, [])
        self.assertEqual(len(self.host.notes), 1)
        self.assertIn("set-gh-token.sh", self.host.notes[0])
        self.t[0] += self.cfg["REVIEW_PAUSE_RETRY_SECONDS"]
        self.runner.tick()                      # still failing: paused again, not told again
        self.assertEqual(len(self.host.notes), 1)
        self.host.gh_good = True
        self.t[0] += self.cfg["REVIEW_PAUSE_RETRY_SECONDS"]
        self.runner.tick()
        self.assertEqual(len(self.host.launched), 1)

    def test_failed_jira_check_pauses(self):
        self.want(1)
        self.host.jira_good = False
        self.runner.tick()
        self.assertIn("set-jira-token.sh", self.host.notes[0])
        self.assertEqual(self.host.launched, [])


class TestCiWait(Base):
    def test_waits_for_required_check_then_starts_after_the_wait(self):
        self.want(1)
        self.host.gh.checks_by_sha[SHA] = [{"name": "make verify", "state": "in_progress"},
                                           {"name": "other", "state": "queued"}]
        self.runner.tick()
        self.assertEqual(self.host.launched, [])
        self.t[0] += 600
        self.runner.tick()
        self.assertEqual(self.host.launched, [])
        self.t[0] += self.cfg["REVIEW_CI_WAIT_SECONDS"]
        self.runner.tick()
        self.assertEqual(len(self.host.launched), 1)

    def test_unrequired_pending_check_does_not_wait(self):
        self.want(1)
        self.host.gh.checks_by_sha[SHA] = [{"name": "other", "state": "queued"}]
        self.runner.tick()
        self.assertEqual(len(self.host.launched), 1)

    def test_finished_required_check_does_not_wait(self):
        self.want(1)
        self.host.gh.checks_by_sha[SHA] = [{"name": "make verify", "state": "success"}]
        self.runner.tick()
        self.assertEqual(len(self.host.launched), 1)


class TestInbox(Base):
    def push(self, pr=7, repo=REPO, who="Priyanshu"):
        self.host.inbox.append({"kind": "review", "repo": repo, "pr": pr, "from": who})
        self.runner.tick()

    def refused(self, why):
        self.assertEqual(self.host.launched, [])
        self.assertEqual(self.entries(), [])
        self.assertEqual(len(self.host.person_notes), 1)
        self.assertEqual(self.host.person_notes[0][0], "Priyanshu")
        self.assertIn(why, self.host.person_notes[0][1])

    def test_push_is_queued_with_position(self):
        self.host.gh.prs[(REPO, 7)] = pr_info()
        self.host.units = 1                     # keep it queued
        self.push()
        e = self.runner.queue.entries()[0]
        self.assertEqual((e.source, e.requested_by, e.pr), ("push", "Priyanshu", 7))
        self.assertEqual(self.host.person_notes, [("Priyanshu", "Queued #7 for Dhrutiman's agent (position 1)")])

    def test_push_duplicate(self):
        self.host.gh.prs[(REPO, 7)] = pr_info()
        self.host.units = 1
        self.push(); self.push()
        self.assertIn("already queued", self.host.person_notes[1][1])

    def test_push_request_for_draft_closed_own_or_uncovered_is_refused_with_reason(self):
        cases = [(pr_info(draft=True), "draft"), (pr_info(state="closed"), "closed"),
                 (pr_info(merged=True, state="closed"), "merged"),
                 (pr_info(author="dhrutiweye"), "own PR"), (pr_info(base="stage"), "master")]
        for info, why in cases:
            with self.subTest(why=why):
                self.setUp()
                self.host.gh.prs[(REPO, 7)] = info
                self.push()
                self.refused(why)

    def test_push_for_uncovered_repo_is_refused(self):
        self.cfg["REVIEW_REPOS"] = [REPO, "WeyeTech/aggregator-nginx-conf"]
        self.runner = self.make_runner()
        self.host.gh.prs[("WeyeTech/aggregator-nginx-conf", 7)] = pr_info()
        self.push(repo="WeyeTech/aggregator-nginx-conf")
        self.refused("don't review")
        self.setUp()
        self.push(repo="WeyeTech/other")
        self.refused("don't review")

    def test_push_github_error_asks_to_try_again(self):
        self.host.gh.fail = True
        self.push()
        self.assertEqual(self.entries(), [])
        self.assertIn("try again", self.host.person_notes[0][1])

    def test_unknown_kind_is_dropped(self):
        self.host.inbox.append({"kind": "weird"})
        self.runner.tick()
        self.assertEqual((self.host.notes, self.host.person_notes), ([], []))

    def test_approve_goes_to_offers_and_replies_to_owner(self):
        self.host.inbox.append({"kind": "approve", "text": "approve 5"})
        self.runner.tick()
        self.assertEqual(self.host.notes, ["Nothing waiting for #5."])

    def test_requester_gets_the_link_when_posted(self):
        self.host.gh.prs[(REPO, 7)] = pr_info()
        self.push()
        self.finish(); self.runner.tick()
        self.assertEqual(self.host.person_notes[-1],
                         ("Priyanshu", "Dhrutiman's agent reviewed #7: https://github.com/%s/pull/7" % REPO))

    def test_requester_dry_run_text(self):
        self.cfg["REVIEW_DRY_RUN"] = True
        self.runner = self.make_runner()
        self.host.gh.prs[(REPO, 7)] = pr_info()
        self.push()
        self.finish(); self.runner.tick()
        self.assertIn("(dry run)", self.host.person_notes[-1][1])
        self.assertNotIn("https://", self.host.person_notes[-1][1])


class TestPoll(Base):
    def test_polls_on_first_tick_then_every_poll_interval(self):
        self.host.units = 1
        self.want(1)
        self.runner.tick()
        self.assertEqual(len(self.entries()), 1)
        self.want(2)
        self.t[0] += 60
        self.runner.tick()
        self.assertEqual(len(self.entries()), 1)
        self.t[0] += self.cfg["REVIEW_POLL_SECONDS"]
        self.runner.tick()
        self.assertEqual(len(self.entries()), 2)

    def test_poll_seconds_zero_turns_the_github_poll_off(self):
        self.cfg["REVIEW_POLL_SECONDS"] = 0
        self.runner = self.make_runner() if hasattr(self, "make_runner") else self.runner
        self.want(1)
        self.runner.tick()
        self.t[0] += 10 ** 7
        self.runner.tick()
        self.assertEqual(self.entries(), [])

    def test_new_head_of_a_reviewed_pr_is_not_queued_until_review_is_requested_again(self):
        self.want(1)
        self.runner.tick(); self.finish(); self.runner.tick()
        self.host.gh.req = {}                       # GitHub drops the request once the review is posted
        self.host.gh.prs[(REPO, 1)] = pr_info(SHA2)  # the author keeps pushing fixes
        for _ in range(3):
            self.t[0] += self.cfg["REVIEW_POLL_SECONDS"]
            self.runner.tick()
        self.assertEqual(self.entries(), [(1, SHA, "done")])
        self.assertEqual(len(self.host.launched), 1)

    def test_rerequested_review_after_new_commits_is_queued(self):
        self.want(1)
        self.runner.tick(); self.finish(); self.runner.tick()
        self.host.gh.req = {}
        self.t[0] += self.cfg["REVIEW_POLL_SECONDS"]
        self.runner.tick()
        self.want(1, sha=SHA2)                       # the author clicks "Re-request review"
        self.t[0] += self.cfg["REVIEW_POLL_SECONDS"]
        self.runner.tick()
        self.assertEqual(self.entries(), [(1, SHA, "done"), (1, SHA2, "running")])
        self.assertEqual(self.runner.queue.entries()[1].source, "github")

    def test_rerequested_review_at_an_already_reviewed_head_is_not_run_again(self):
        self.want(1)
        self.runner.tick(); self.finish(); self.runner.tick()
        self.t[0] += self.cfg["REVIEW_POLL_SECONDS"]
        self.runner.tick()                           # still listed as requested at the same head
        self.assertEqual(self.entries(), [(1, SHA, "done")])
        self.assertEqual(len(self.host.launched), 1)

    def test_closed_pr_is_not_rereviewed(self):
        self.want(1)
        self.runner.tick(); self.finish(); self.runner.tick()
        self.host.gh.req = {}
        self.host.gh.prs[(REPO, 1)] = pr_info(SHA2, state="closed")
        self.t[0] += self.cfg["REVIEW_POLL_SECONDS"]
        self.runner.tick()
        self.assertEqual(self.entries(), [(1, SHA, "done")])

    def test_github_error_in_poll_is_retried_next_tick(self):
        self.host.gh.fail = True
        self.runner.tick()
        self.assertEqual(self.entries(), [])
        self.host.gh.fail = False
        self.want(1)
        self.runner.tick()
        self.assertEqual(len(self.host.launched), 1)

    def test_stale_queue_entries_are_pruned_on_start(self):
        q = self.runner.queue
        q.offer(rq.Entry(REPO, 9, "old", "github", 1)); q.mark(REPO, 9, "old", "running"); q.mark(REPO, 9, "old", "done")
        self.t[0] += 31 * 86400
        self.make_runner()
        self.assertEqual(self.entries(), [])


class TestState(Base):
    def test_runner_json_is_private(self):
        self.want(1)
        self.runner.tick()
        path = os.path.join(self.tmp.name, self.cfg["REVIEW_OWNER"], "runner.json")
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        self.assertEqual(self.state()["current"]["pr"], 1)


if __name__ == "__main__":
    unittest.main()


AV = "WeyeTech/AudioVerse"


class TestStackRepos(Base):
    """REVIEW_STACK_REPOS: only those repos' PRs run on the stack; the others are reviewed reading-only."""
    def setUp(self):
        super().setUp()
        self.cfg.update(REVIEW_STACK=True, REVIEW_REPOS=[REPO, AV], REVIEW_STACK_REPOS=[REPO])
        self.runner = self.make_runner()
        self.host.teardowns.clear()

    def queue_pr(self, repo, pr=1, **kw):
        self.host.gh.prs[(repo, pr)] = pr_info(**kw)
        self.runner.queue.offer(rq.Entry(repo, pr, SHA, "push", 10, requested_by="Dhrutiman"))

    def envs(self):
        argv = self.host.launched[-1][0]
        return [argv[i + 1] for i, a in enumerate(argv) if a == "--setenv"]

    def test_uncovered_repo_starts_below_the_gate_and_reads_only(self):
        self.queue_pr(AV)
        self.host.mem = 2.0
        self.runner.tick()
        self.assertEqual(len(self.host.launched), 1)
        env = self.envs()
        self.assertFalse(any(e.startswith("PR_STACK_PROJECT=") for e in env))
        self.assertIn("PR_STACK_OFF_REASON=no test stack for WeyeTech/AudioVerse", env)

    def test_stack_repo_still_gated_and_gets_the_stack(self):
        self.queue_pr(REPO)
        self.host.mem = 2.0
        self.runner.tick()
        self.assertEqual(self.host.launched, [])
        self.host.mem = 9.0
        self.runner.tick()
        self.assertIn("PR_STACK_PROJECT=prreview", self.envs())
        self.assertFalse(any(e.startswith("PR_STACK_OFF_REASON=") for e in self.envs()))

    def test_default_stack_repos_is_voicelog_only(self):
        cfg = review_config.load(os.path.join(self.tmp.name, "none.env"))
        self.assertEqual(cfg["REVIEW_STACK_REPOS"], ["WeyeTech/voiceLog"])


class TestLlmProxy(Base):
    """An AudioVerse run on the stack gets the model proxy and voiceLog master; the proxy never outlives the run."""
    def setUp(self):
        super().setUp()
        self.cfg.update(REVIEW_STACK=True, REVIEW_REPOS=[REPO, AV], REVIEW_STACK_REPOS=[REPO, AV])
        self.runner = self.make_runner()
        self.host.teardowns.clear()

    def queue_pr(self, repo, pr=1):
        self.host.gh.prs[(repo, pr)] = pr_info()
        self.runner.queue.offer(rq.Entry(repo, pr, SHA, "push", 10, requested_by="Dhrutiman"))

    def stops(self):
        return getattr(self.host, "proxy_stops", 0)

    def test_audioverse_run_prepares_master_starts_proxy_before_launch(self):
        self.queue_pr(AV)
        self.runner.tick()
        self.assertEqual(self.prepare_kw[-1], {"voicelog_master": True})
        self.assertEqual(len(self.host.proxy_starts), 1)
        self.assertTrue(self.host.proxy_starts[0].endswith("r-1-" + SHA[:7]))
        env = [self.host.launched[-1][0][i + 1] for i, a in enumerate(self.host.launched[-1][0]) if a == "--setenv"]
        self.assertIn("AV_LLM_BASE_URL=http://prreview-llm-proxy:4000", env)

    def test_voicelog_run_gets_no_proxy_and_no_master(self):
        self.queue_pr(REPO)
        self.runner.tick()
        self.assertEqual(self.prepare_kw[-1], {})
        self.assertFalse(getattr(self.host, "proxy_starts", []))

    def _env(self):
        argv = self.host.launched[-1][0]
        return [argv[i + 1] for i, a in enumerate(argv) if a == "--setenv"]

    def test_proxy_start_failure_runs_the_review_without_level_2(self):
        self.host.proxy_ok = False
        self.queue_pr(AV)
        self.runner.tick()
        self.assertEqual(len(self.host.launched), 1)          # reading and Level 1 still run
        env = self._env()
        self.assertIn("AV_LLM_OFF_REASON=the model proxy did not start", env)
        self.assertFalse([e for e in env if e.startswith(("AV_LLM_BASE_URL", "AV_LLM_USAGE_LOG", "VL_MASTER_DIR"))])
        self.assertIn("PR_STACK_PROJECT=prreview", env)
        self.assertGreaterEqual(self.stops(), 1)
        self.assertEqual([e.status for e in self.runner.queue.entries()], ["running"])

    def test_proxy_start_raising_is_a_failed_start_too(self):
        self.host.proxy_raises = True
        self.queue_pr(AV)
        self.runner.tick()
        self.assertEqual(len(self.host.launched), 1)
        self.assertIn("AV_LLM_OFF_REASON=the model proxy did not start", self._env())
        self.assertGreaterEqual(self.stops(), 1)

    def test_proxy_stopped_after_ok_failed_and_timeout(self):
        for i, (rc, out) in enumerate(((0, OK_JSON), (1, "garbage"), (124, ""))):
            self.host.stdout = out
            self.t[0] += 2000
            self.queue_pr(AV, pr=i + 1)
            before = self.stops()
            self.runner.tick()
            self.host.handles[-1].rc = rc
            self.runner.tick()
            self.assertGreater(self.stops(), before, "run %d" % i)

    def test_missing_key_file_runs_the_review_without_level_2_and_says_why(self):
        self.host.proxy_ok = False
        self.host.llm_proxy_permanent_failure = "key file missing"
        self.queue_pr(AV)
        self.runner.tick()
        self.assertEqual(len(self.host.launched), 1)
        self.assertEqual(len(self.host.proxy_starts), 1)
        self.assertIn("AV_LLM_OFF_REASON=the model proxy did not start: key file missing", self._env())

    def test_launch_failure_after_proxy_start_stops_the_proxy(self):
        self.queue_pr(AV)
        before = self.stops()
        with mock.patch.object(rr.review_session, "launch_argv", side_effect=RuntimeError("x")):
            self.runner.tick()
        self.assertEqual(self.host.launched, [])
        self.assertGreater(self.stops(), before)

    def test_host_launch_raising_stops_the_proxy(self):
        self.queue_pr(AV)
        before = self.stops()
        with mock.patch.object(self.host, "launch", side_effect=OSError("x")):
            self.runner.tick()
        self.assertGreater(self.stops(), before)

    def test_teardown_also_stops_the_proxy(self):
        before = self.stops()
        self.runner._teardown()
        self.assertEqual(self.stops(), before + 1)

    def test_no_proxy_calls_with_the_stack_off(self):
        self.cfg["REVIEW_STACK"] = False
        self.runner = self.make_runner()
        self.host.proxy_stops = 0
        self.queue_pr(AV)
        self.runner.tick()
        self.assertFalse(getattr(self.host, "proxy_starts", []))
        self.assertEqual(self.stops(), 0)


class TestSystemHostProxy(unittest.TestCase):
    """SystemHost.start_llm_proxy / stop_llm_proxy with a fake subprocess.run: never raise, never touch the key."""
    KEY = "sk-the-secret-content"

    def setUp(self):
        import importlib.machinery
        import importlib.util
        path = os.path.join(HERE, "..", "usr", "local", "bin", "claude-review-runner")
        loader = importlib.machinery.SourceFileLoader("claude_review_runner_bin3", path)
        self.mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(self.mod)
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.key = os.path.join(self.tmp.name, "key")
        with open(self.key, "w") as f:
            f.write(self.KEY)
        self.run_dir = os.path.join(self.tmp.name, "run")
        os.makedirs(self.run_dir)
        self.cfg = review_config.load(os.path.join(self.tmp.name, "none.env"))
        self.cfg.update(REVIEW_STATE_DIR=self.tmp.name, REVIEW_LLM_KEY_FILE=self.key)
        self.host = object.__new__(self.mod.SystemHost)
        self.host.cfg, self.host.owner = self.cfg, self.cfg["REVIEW_OWNER"]
        self.calls = []
        self.run_rc, self.exec_rc = 0, 0

    def fake_run(self, argv, **kw):
        self.calls.append(list(argv))
        rc = self.run_rc if argv[1] == "run" else (self.exec_rc if argv[1] == "exec" else 0)
        return mock.Mock(returncode=rc, stdout="", stderr="boom")

    def start(self):
        with mock.patch.object(self.mod.subprocess, "run", self.fake_run), \
                mock.patch.object(self.mod.time, "sleep", lambda s: None):
            return self.host.start_llm_proxy(self.run_dir)

    def test_start_removes_old_then_runs_the_proven_command(self):
        self.assertTrue(self.start())
        self.assertEqual(self.calls[0], ["docker", "rm", "-f", "prreview-llm-proxy"])
        run = [c for c in self.calls if c[1] == "run"][0]
        self.assertEqual(run[:3], ["docker", "run", "-d"])
        joined = " ".join(run)
        for want in ("--name prreview-llm-proxy", "--network prreview-net", "--label claude-review.llm-proxy=1",
                     "--memory 256m", "--read-only", "--tmpfs /tmp",
                     "-v /usr/local/lib/claude-agent/llm_alias_proxy.py:/app/proxy.py:ro",
                     "-v %s:/run/secrets/llm-key:ro" % self.key,
                     "-v %s/llm:/var/log/llm-proxy" % self.run_dir,
                     "-e LLM_PROXY_MAX_REQUESTS=400", "-e LLM_PROXY_MAX_TOKENS=3000000",
                     "-e LLM_PROXY_UPSTREAM=https://litellm.staging-we.com"):
            self.assertIn(want, joined)
        self.assertEqual(run[-3:], ["python:3.12-slim", "python", "/app/proxy.py"])
        self.assertNotIn("com.docker.compose.project", joined)
        self.assertNotIn("-p ", joined)   # no published port
        self.assertTrue(any(c[1] == "exec" and "/health" in " ".join(c) for c in self.calls))
        self.assertEqual(os.stat(os.path.join(self.run_dir, "llm")).st_mode & 0o777, 0o755)

    def test_missing_network_is_created_with_compose_labels_before_run(self):
        orig = self.fake_run
        def run(argv, **kw):
            self.calls.append(list(argv))
            return mock.Mock(returncode=1 if argv[1:3] == ["network", "inspect"] else 0, stdout="", stderr="")
        self.fake_run = run
        self.assertTrue(self.start())
        verbs = [c[1:3] for c in self.calls]
        self.assertEqual(self.calls[verbs.index(["network", "create"])],
                         ["docker", "network", "create", "--label", "com.docker.compose.project=prreview",
                          "--label", "com.docker.compose.network=vylo-dev", "prreview-net"])
        self.assertLess(verbs.index(["network", "create"]), [c[1] for c in self.calls].index("run"))

    def test_existing_network_is_not_created(self):
        self.assertTrue(self.start())
        self.assertIn(["network", "inspect"], [c[1:3] for c in self.calls])
        self.assertNotIn(["network", "create"], [c[1:3] for c in self.calls])

    def test_key_content_never_in_any_argv(self):
        self.start()
        self.assertNotIn(self.KEY, " ".join(" ".join(c) for c in self.calls))

    def test_default_key_file_is_under_the_owners_state_dir(self):
        self.cfg["REVIEW_LLM_KEY_FILE"] = ""
        d = os.path.join(self.tmp.name, self.cfg["REVIEW_OWNER"])
        os.makedirs(d)
        with open(os.path.join(d, "staging-litellm-key"), "w") as f:
            f.write(self.KEY)
        self.assertTrue(self.start())
        self.assertIn("-v %s/staging-litellm-key:/run/secrets/llm-key:ro" % d, " ".join([c for c in self.calls if c[1] == "run"][0]))

    def test_missing_key_file_is_false_and_names_the_file_not_content(self):
        os.remove(self.key)
        with mock.patch.object(self.mod.log, "warning") as warn:
            self.assertFalse(self.start())
        logged = " ".join(str(a) for c in warn.call_args_list for a in c.args)
        self.assertIn(self.key, logged)
        self.assertNotIn(self.KEY, logged)
        self.assertEqual(self.calls, [])

    def test_docker_run_failure_removes_the_container_and_is_false(self):
        self.run_rc = 1
        self.assertFalse(self.start())
        self.assertEqual(self.calls[-1], ["docker", "rm", "-f", "prreview-llm-proxy"])

    def test_health_never_answering_is_false(self):
        self.exec_rc = 1
        ticks = iter([0, 0, 5, 30, 30, 30, 30, 30])
        with mock.patch.object(self.mod.subprocess, "run", self.fake_run), \
                mock.patch.object(self.mod.time, "sleep", lambda s: None), \
                mock.patch.object(self.mod.time, "time", lambda: next(ticks)):
            self.assertFalse(self.host.start_llm_proxy(self.run_dir))
        self.assertEqual(self.calls[-1], ["docker", "rm", "-f", "prreview-llm-proxy"])

    def test_nothing_raises(self):
        def boom(argv, **kw):
            raise OSError("no docker")
        with mock.patch.object(self.mod.subprocess, "run", boom):
            self.assertFalse(self.host.start_llm_proxy(self.run_dir))
            self.assertIsNone(self.host.stop_llm_proxy())

    def test_stop_removes_the_container(self):
        with mock.patch.object(self.mod.subprocess, "run", self.fake_run):
            self.host.stop_llm_proxy()
        self.assertEqual(self.calls, [["docker", "rm", "-f", "prreview-llm-proxy"]])


class TestOwnPR(Base):
    """The owner may ask for a review of their own PR, even a draft. GitHub lets nobody approve or request changes
    on their own PR, so it is posted as a comment and no approval is offered."""
    def setUp(self):
        super().setUp()
        self.host.gh.prs[(REPO, 7)] = pr_info(author="dhrutiweye", draft=True)

    def push(self, who="Dhrutiman"):
        self.host.inbox.append({"kind": "review", "repo": REPO, "pr": 7, "from": who})
        self.runner.tick()

    def test_owner_request_for_own_draft_is_queued(self):
        self.host.units = 1
        self.push()
        self.assertEqual([(e.pr, e.source) for e in self.runner.queue.entries()], [(7, "push")])

    def test_colleague_request_for_owners_pr_is_still_refused(self):
        self.push(who="Priyanshu")
        self.assertEqual(self.entries(), [])
        self.assertIn("draft", self.host.person_notes[0][1])

    def test_owner_request_for_someone_elses_draft_is_still_refused(self):
        self.host.gh.prs[(REPO, 7)] = pr_info(draft=True)
        self.push()
        self.assertEqual(self.entries(), [])

    def run_own(self, blocked):
        self.blocked = blocked
        self.push()
        self.finish()
        self.runner.tick()

    def test_own_pr_blocked_is_posted_as_a_comment_without_an_offer(self):
        self.run_own(True)
        self.assertEqual([p[3] for p in self.host.gh.posted], ["COMMENT"])
        self.assertNotIn('"approve 7"', " ".join(self.host.notes))
        self.assertIn("your own PR", " ".join(self.host.notes))
        self.assertEqual(self.host.person_notes[-1][0], "Dhrutiman")
        self.assertIn("Queued", self.host.person_notes[-1][1])   # no second "reviewed #7" note to the owner
        self.assertEqual(self.runner.offers._load(), {})          # nothing to approve

    def test_own_pr_clean_is_posted_as_a_comment_without_an_offer(self):
        self.run_own(False)
        self.assertEqual([p[3] for p in self.host.gh.posted], ["COMMENT"])
        self.assertNotIn('"approve 7"', " ".join(self.host.notes))

    def test_own_pr_is_not_rereviewed_by_the_poll(self):
        self.run_own(False)
        self.host.gh.prs[(REPO, 7)] = pr_info(SHA2, author="dhrutiweye", draft=True)
        self.t[0] += 10_000
        self.runner.tick()
        self.assertEqual([(e.pr, e.sha) for e in self.runner.queue.entries() if e.status == "queued"], [])

    def test_login_case_does_not_hide_an_own_pr(self):
        self.host.gh.prs[(REPO, 7)] = pr_info(author="DhrutiWeye", draft=True)
        self.run_own(True)
        self.assertEqual([p[3] for p in self.host.gh.posted], ["COMMENT"])
        self.assertEqual(self.runner.offers._load(), {})

    def test_the_owner_by_linux_user_name_counts(self):
        self.host.units = 1
        self.push(who="dhrutiman")      # the box's people store names the owner by their Linux user
        self.assertEqual([e.pr for e in self.runner.queue.entries()], [7])

    def test_another_name_is_not_the_owner(self):
        self.push(who="dhrutiman-review")
        self.assertEqual(self.entries(), [])


class TestStackReposConfig(unittest.TestCase):
    def test_multi_and_empty_values(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "r.env")
            for line, want in (("REVIEW_STACK_REPOS=WeyeTech/voiceLog, WeyeTech/AudioVerse",
                                ["WeyeTech/voiceLog", "WeyeTech/AudioVerse"]),
                               ("REVIEW_STACK_REPOS=", [])):
                with open(p, "w") as f:
                    f.write(line + "\n")
                self.assertEqual(review_config.load(p)["REVIEW_STACK_REPOS"], want)

