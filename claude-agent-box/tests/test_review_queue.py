"""Tests for the PR review queue (review_queue.py). No network.

  python3 -m unittest tests.test_review_queue     (from the bundle directory)
"""
import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "usr", "local", "lib", "claude-agent"))
import review_queue as rq  # noqa: E402

NOW = 1_000_000.0


def entry(pr=1, sha="a", source="push", size=10, **kw):
    return rq.Entry(repo="WeyeTech/voiceLog", pr=pr, sha=sha, source=source, size=size, **kw)


class TestForce(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.q = rq.Queue(os.path.join(self.tmp.name, "queue.json"), now=lambda: NOW)

    def test_force_readds_a_done_sha(self):
        self.q.offer(entry(sha="a")); self.q.mark("WeyeTech/voiceLog", 1, "a", "running")
        self.q.mark("WeyeTech/voiceLog", 1, "a", "done")
        self.assertEqual(self.q.offer(entry(sha="a")), "duplicate")
        self.assertEqual(self.q.offer(entry(sha="a"), force=True), "added")
        self.assertEqual([e.status for e in self.q.entries()], ["done", "queued"])

    def test_force_does_not_duplicate_queued_or_running(self):
        self.q.offer(entry(sha="a"))
        self.assertEqual(self.q.offer(entry(sha="a"), force=True), "duplicate")
        self.q.mark("WeyeTech/voiceLog", 1, "a", "running")
        self.assertEqual(self.q.offer(entry(sha="a"), force=True), "duplicate")
        self.assertEqual(len(self.q.entries()), 1)


class TestQueue(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "queue.json")
        self.t = NOW
        self.q = rq.Queue(self.path, now=lambda: self.t)

    def test_corrupt_state_file_logs_one_warning_and_reads_as_empty(self):
        with open(self.path, "w") as f:
            f.write("{not json")
        with mock.patch.object(rq.log, "warning") as w:
            self.assertEqual(self.q.entries(), [])
        self.assertEqual(w.call_count, 1)

    def test_missing_state_file_is_quiet(self):
        with mock.patch.object(rq.log, "warning") as w:
            self.assertEqual(self.q.entries(), [])
        w.assert_not_called()

    def status_of(self, pr, sha):
        return [e.status for e in self.q.entries() if e.pr == pr and e.sha == sha]

    def test_push_beats_github_beats_rereview(self):
        self.q.offer(entry(pr=3, source="rereview", pushed_at=NOW - 9999))
        self.q.offer(entry(pr=2, source="github"))
        self.q.offer(entry(pr=1, source="push"))
        self.assertEqual(self.q.next_ready(600).pr, 1)

    def test_smaller_diff_first_within_a_source(self):
        self.q.offer(entry(pr=1, size=900))
        self.q.offer(entry(pr=2, size=40))
        self.assertEqual(self.q.next_ready(600).pr, 2)

    def test_same_sha_is_duplicate(self):
        self.assertEqual(self.q.offer(entry()), "added")
        self.assertEqual(self.q.offer(entry()), "duplicate")
        self.assertEqual(len(self.q.entries()), 1)

    def test_done_sha_is_duplicate(self):
        self.q.offer(entry())
        self.q.mark("WeyeTech/voiceLog", 1, "a", "done")
        self.assertEqual(self.q.offer(entry()), "duplicate")

    def test_new_head_cancels_queued_or_running(self):
        self.q.offer(entry(sha="a"))
        self.assertEqual(self.q.offer(entry(sha="b")), "replaced")
        self.assertEqual(self.status_of(1, "a"), ["cancelled"])
        self.q.mark("WeyeTech/voiceLog", 1, "b", "running")
        self.assertEqual(self.q.offer(entry(sha="c")), "replaced")
        self.assertEqual(self.status_of(1, "b"), ["cancelled"])
        self.assertEqual(self.status_of(1, "c"), ["queued"])

    def test_new_head_after_done_is_added_not_replaced(self):
        self.q.offer(entry(sha="a"))
        self.q.mark("WeyeTech/voiceLog", 1, "a", "done")
        self.assertEqual(self.q.offer(entry(sha="b")), "added")
        self.assertEqual(self.status_of(1, "a"), ["done"])

    def test_rereview_waits_for_debounce(self):
        self.q.offer(entry(source="rereview", pushed_at=NOW - 300))
        self.assertIsNone(self.q.next_ready(600))
        self.t = NOW + 301
        self.assertEqual(self.q.next_ready(600).pr, 1)

    def test_debounce_only_for_rereview(self):
        self.q.offer(entry(source="push"))
        self.assertEqual(self.q.next_ready(600).pr, 1)

    def test_pushed_at_defaults_to_queued_at(self):
        self.q.offer(entry())
        e = self.q.entries()[0]
        self.assertEqual(e.queued_at, NOW)
        self.assertEqual(e.pushed_at, NOW)

    def test_nothing_ready_while_one_is_running(self):
        self.q.offer(entry(pr=1)); self.q.offer(entry(pr=2))
        self.q.mark("WeyeTech/voiceLog", 1, "a", "running")
        self.assertIsNone(self.q.next_ready(600))

    def test_running_counts_an_attempt(self):
        self.q.offer(entry())
        self.q.mark("WeyeTech/voiceLog", 1, "a", "running")
        self.assertEqual(self.q.entries()[0].attempts, 1)

    def test_recover_requeues_running(self):
        self.q.offer(entry())
        self.q.mark("WeyeTech/voiceLog", 1, "a", "running")
        self.q.recover()
        self.assertEqual(self.status_of(1, "a"), ["queued"])
        self.assertEqual(self.q.next_ready(600).pr, 1)

    def test_reviewed_sha_is_latest_done(self):
        self.assertIsNone(self.q.reviewed_sha("WeyeTech/voiceLog", 1))
        self.q.offer(entry(sha="a")); self.q.mark("WeyeTech/voiceLog", 1, "a", "done")
        self.q.offer(entry(sha="b")); self.q.mark("WeyeTech/voiceLog", 1, "b", "done")
        self.q.offer(entry(sha="c"))
        self.assertEqual(self.q.reviewed_sha("WeyeTech/voiceLog", 1), "b")

    def test_open_reviewed_excludes_prs_with_pending_work(self):
        for pr in (1, 2):
            self.q.offer(entry(pr=pr)); self.q.mark("WeyeTech/voiceLog", pr, "a", "done")
        self.q.offer(entry(pr=3)); self.q.mark("WeyeTech/voiceLog", 3, "a", "failed")
        self.q.offer(entry(pr=2, sha="b"))
        self.assertEqual(self.q.open_reviewed(), [("WeyeTech/voiceLog", 1, "a")])

    def test_state_survives_reload(self):
        self.q.offer(entry(pr=7, sha="x", requested_by="Anshul", size=5))
        self.q.mark("WeyeTech/voiceLog", 7, "x", "running")
        again = rq.Queue(self.path, now=lambda: self.t)
        (e,) = again.entries()
        self.assertEqual((e.pr, e.sha, e.status, e.requested_by, e.size), (7, "x", "running", "Anshul", 5))
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)

    def test_missing_or_corrupt_file_is_an_empty_queue(self):
        self.assertEqual(self.q.entries(), [])
        with open(self.path, "w") as f:
            f.write("{not json")
        self.assertEqual(self.q.entries(), [])


class TestPrune(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.t = [NOW]
        self.q = rq.Queue(os.path.join(self.tmp.name, "queue.json"), now=lambda: self.t[0])

    def test_prune_drops_old_finished_entries_only(self):
        for pr, status in ((1, "done"), (2, "failed"), (3, "cancelled"), (4, "queued"), (5, "done")):
            if pr == 5:
                self.t[0] = NOW + 40 * 86400  # newer than the cut
            self.q.offer(entry(pr=pr))
            if status != "queued":
                self.q.mark("WeyeTech/voiceLog", pr, "a", "running")
                self.q.mark("WeyeTech/voiceLog", pr, "a", status)
        self.t[0] = NOW + 45 * 86400
        self.q.prune(30 * 86400)
        self.assertEqual(sorted(e.pr for e in self.q.entries()), [4, 5])


if __name__ == "__main__":
    unittest.main()
