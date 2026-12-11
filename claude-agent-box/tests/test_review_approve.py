"""Tests for PR review approvals (review_approve.py). No network.

  python3 -m unittest tests.test_review_approve     (from the bundle directory)
"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "usr", "local", "lib", "claude-agent"))
import review_approve as ra  # noqa: E402
from review_github import GitHubError  # noqa: E402

NOW = 1_000_000.0
REPO = "WeyeTech/voiceLog"
OTHER = "WeyeTech/stt-platform"
SHA = "a" * 40
NEW = "b" * 40


class FakeGH:
    def __init__(self):
        self.prs, self.posted, self.fail_pr, self.fail_post, self.calls = {}, [], False, False, []

    def set(self, repo, n, head=SHA, state="open", merged=False, size=7):
        self.prs[(repo, n)] = {"state": state, "merged": merged, "draft": False, "base": "master",
                               "author": "x", "head_sha": head, "title": "t", "size": size}

    def pr(self, repo, n):
        self.calls.append("pr")
        if self.fail_pr:
            raise GitHubError("gh api")
        return self.prs[(repo, n)]

    def post_review(self, repo, n, sha, event, body):
        self.calls.append("post")
        if self.fail_post:
            raise GitHubError("gh api")
        self.posted.append((repo, n, sha, event, body))


class FakeQueue:
    def __init__(self):
        self.offered = []

    def offer(self, entry, force=False):
        entry.forced = force
        self.offered.append(entry)
        return "added"


class T(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "offers.json")
        self.t = NOW
        self.gh, self.q = FakeGH(), FakeQueue()
        self.gh.set(REPO, 5)
        self.o = self.mk()

    def mk(self, **kw):
        kw.setdefault("repos", (REPO, OTHER))
        return ra.Offers(self.path, now=lambda: self.t, **kw)

    def h(self, cmd, o=None):
        return (o or self.o).handle(cmd, self.gh, self.q)

    def test_clean_offer_approves_pinned_sha_with_fixed_body(self):
        self.o.offer(REPO, 5, SHA, [])
        self.assertEqual(self.h("approve 5"), "#5 approved at aaaaaaa.")
        self.assertEqual(self.gh.posted, [(REPO, 5, SHA, "APPROVE",
                                           "Approved by Dhrutiman after the agent review of aaaaaaa")])
        self.assertEqual(self.h("approve 5"), "Nothing waiting for #5.")  # offer dropped
        self.assertEqual(len(self.gh.posted), 1)

    def test_an_offer_on_your_own_pr_never_approves(self):
        for dry in (False, True):
            with self.subTest(dry_run=dry):
                o = self.mk(owner_login="DhrutiWeye", dry_run=dry)
                self.gh.prs[(REPO, 5)]["author"] = "dhrutiweye"
                o.offer(REPO, 5, SHA, [])
                self.assertEqual(self.h("approve 5", o), "#5 is your own PR; nothing to approve.")
                self.assertEqual(self.gh.posted, [])
                self.assertEqual(self.h("approve 5", o), "Nothing waiting for #5.")   # offer dropped

    def test_head_moved_refuses_and_requeues(self):
        self.o.offer(REPO, 5, SHA, [])
        self.gh.set(REPO, 5, head=NEW, size=9)
        self.t += 60
        self.assertEqual(self.h("approve 5"), "#5 moved to bbbbbbb, re-reviewing.")
        self.assertEqual(self.gh.posted, [])
        e = self.q.offered[0]
        self.assertEqual((e.repo, e.pr, e.sha, e.source, e.size, e.pushed_at), (REPO, 5, NEW, "rereview", 9, self.t))
        self.assertEqual(self.h("approve 5"), "Nothing waiting for #5.")

    def test_older_than_72h_refuses(self):
        self.o.offer(REPO, 5, SHA, [])
        self.t += 259200 + 1
        self.assertEqual(self.h("approve 5"), "The review of #5 is older than 72 hours; re-reviewing it.")
        self.assertEqual(self.gh.posted, [])
        self.assertEqual(self.q.offered[0].sha, SHA)
        self.assertEqual(self.q.offered[0].source, "rereview")
        self.assertTrue(self.q.offered[0].forced)

    def test_stale_offer_really_queues_in_a_real_queue(self):
        import review_queue as rq
        q = rq.Queue(os.path.join(self.tmp.name, "queue.json"), now=lambda: self.t)
        q.offer(rq.Entry(REPO, 5, SHA, "github", 7))
        q.mark(REPO, 5, SHA, "running"); q.mark(REPO, 5, SHA, "done")
        self.o.offer(REPO, 5, SHA, [])
        self.t += 259200 + 1
        self.assertEqual(self.o.handle("approve 5", self.gh, q),
                         "The review of #5 is older than 72 hours; re-reviewing it.")
        queued = [e for e in q.entries() if e.status == "queued"]
        self.assertEqual([(e.pr, e.sha, e.source) for e in queued], [(5, SHA, "rereview")])

    def test_exactly_72h_still_counts(self):
        self.o.offer(REPO, 5, SHA, [])
        self.t += 259200
        self.assertEqual(self.h("approve 5"), "#5 approved at aaaaaaa.")

    def test_blocked_needs_yes_n_and_yes_alone_does_nothing(self):
        self.o.offer(REPO, 5, SHA, ["Race in sweep", "No index"])
        self.assertEqual(self.h("approve 5"),
                         '#5 has 2 blocker(s): Race in sweep; No index — approve anyway? Reply "yes 5".')
        self.assertEqual(self.gh.posted, [])
        self.assertEqual(self.h("approve 5"),  # approve again never approves a blocked PR
                         '#5 has 2 blocker(s): Race in sweep; No index — approve anyway? Reply "yes 5".')
        self.assertEqual(self.gh.posted, [])
        self.assertEqual(self.h("yes"), "Not a command I know.")
        self.assertEqual(self.gh.posted, [])
        self.assertEqual(self.h("yes 5"), "#5 approved at aaaaaaa.")
        self.assertEqual(len(self.gh.posted), 1)

    def test_yes_without_pending_says_nothing_waiting(self):
        self.assertEqual(self.h("yes 5"), "Nothing waiting for #5.")
        self.o.offer(REPO, 5, SHA, ["x"])
        self.assertEqual(self.h("yes 5"), "Nothing waiting for #5.")
        self.o.offer(REPO, 6, SHA, [])
        self.assertEqual(self.h("yes 6"), "Nothing waiting for #6.")
        self.assertEqual(self.gh.posted, [])

    def test_closed_pr_refuses(self):
        self.o.offer(REPO, 5, SHA, [])
        self.gh.set(REPO, 5, state="closed")
        self.assertEqual(self.h("approve 5"), "#5 is closed; nothing to approve.")
        self.assertEqual(self.gh.posted, [])
        self.assertEqual(self.h("approve 5"), "Nothing waiting for #5.")

    def test_merged_pr_refuses(self):
        self.o.offer(REPO, 5, SHA, [])
        self.gh.set(REPO, 5, state="closed", merged=True)
        self.assertEqual(self.h("approve 5"), "#5 is merged; nothing to approve.")
        self.assertEqual(self.gh.posted, [])

    def test_dry_run_never_calls_post_review(self):
        o = self.mk(dry_run=True)
        o.offer(REPO, 5, SHA, [])
        self.assertEqual(self.h("approve 5", o), "[dry run] #5 would be approved at aaaaaaa.")
        self.assertNotIn("post", self.gh.calls)
        self.assertEqual(self.h("approve 5", o), "Nothing waiting for #5.")

    def test_repo_qualified_command(self):
        self.o.offer(REPO, 5, SHA, [])
        self.assertEqual(self.h("APPROVE  %s#5 " % REPO), "#5 approved at aaaaaaa.")

    def test_command_is_case_insensitive_and_trimmed(self):
        self.o.offer(REPO, 5, SHA, [])
        self.assertEqual(self.h("  APPROVE 5  "), "#5 approved at aaaaaaa.")

    def test_uncovered_repo(self):
        self.assertEqual(self.h("approve evil/repo#5"), "I don't review evil/repo.")
        self.assertEqual(self.gh.calls, [])

    def test_ambiguous_number_across_repos(self):
        self.gh.set(OTHER, 5)
        self.o.offer(REPO, 5, SHA, [])
        self.o.offer(OTHER, 5, SHA, [])
        self.assertEqual(self.h("approve 5"), 'Which one? Reply "approve <repo>#<N>".')
        self.assertEqual(self.gh.posted, [])
        self.assertEqual(self.h("approve %s#5" % OTHER), "#5 approved at aaaaaaa.")
        self.assertEqual(self.gh.posted[0][0], OTHER)

    def test_offers_for_uncovered_repos_are_not_found_by_number(self):
        self.o.offer("evil/repo", 5, SHA, [])
        self.assertEqual(self.h("approve 5"), "Nothing waiting for #5.")

    def test_unknown_command(self):
        for c in ("approve", "approve all", "yes please", "approve 5 now", "", "approve #5"):
            self.assertEqual(self.h(c), "Not a command I know.", c)

    def test_github_error_on_post_keeps_offer_and_confirm(self):
        self.o.offer(REPO, 5, SHA, ["x"])
        self.h("approve 5")
        self.gh.fail_post = True
        self.assertEqual(self.h("yes 5"), "Could not approve #5: GitHub error, try again.")
        self.gh.fail_post = False
        self.assertEqual(self.h("yes 5"), "#5 approved at aaaaaaa.")  # confirm survived

    def test_github_error_on_pr_read_keeps_offer(self):
        self.o.offer(REPO, 5, SHA, [])
        self.gh.fail_pr = True
        self.assertEqual(self.h("approve 5"), "Could not approve #5: GitHub error, try again.")
        self.assertEqual(self.gh.posted, [])
        self.gh.fail_pr = False
        self.assertEqual(self.h("approve 5"), "#5 approved at aaaaaaa.")

    def test_head_check_happens_before_posting_in_yes_path(self):
        self.o.offer(REPO, 5, SHA, ["x"])
        self.h("approve 5")
        self.gh.set(REPO, 5, head=NEW)
        self.gh.calls.clear()
        self.assertEqual(self.h("yes 5"), "#5 moved to bbbbbbb, re-reviewing.")
        self.assertEqual(self.gh.posted, [])
        self.assertEqual(self.gh.calls, ["pr"])
        self.assertEqual(self.q.offered[0].sha, NEW)

    def test_pr_is_read_before_every_post(self):
        self.o.offer(REPO, 5, SHA, [])
        self.h("approve 5")
        self.assertEqual(self.gh.calls, ["pr", "post"])

    def test_state_persists_across_instances_with_mode_600(self):
        self.o.offer(REPO, 5, SHA, ["x"])
        self.h("approve 5")
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        o2 = self.mk()
        self.assertEqual(self.h("yes 5", o2), "#5 approved at aaaaaaa.")

    def test_newer_offer_replaces_and_resets_confirm(self):
        self.o.offer(REPO, 5, SHA, ["x"])
        self.h("approve 5")
        self.gh.set(REPO, 5, head=NEW)
        self.o.offer(REPO, 5, NEW, ["x"])
        self.assertEqual(self.h("yes 5"), "Nothing waiting for #5.")
        self.assertEqual(self.gh.posted, [])

    def test_corrupt_state_file_means_no_offers(self):
        with open(self.path, "w") as f:
            f.write("{not json")
        self.assertEqual(self.h("approve 5"), "Nothing waiting for #5.")

    def test_malformed_offer_is_no_offer(self):
        import json
        good = {"sha": SHA, "blockers": [], "offered_at": NOW}
        for bad in ({k: v for k, v in good.items() if k != k2} for k2 in good):
            with open(self.path, "w") as f:
                json.dump({"%s#5" % REPO: bad}, f)
            self.assertEqual(self.h("approve 5"), "Nothing waiting for #5.")
            self.assertEqual(self.h("approve %s#5" % REPO), "Nothing waiting for #5.")
        self.assertEqual(self.gh.posted, [])

    def test_command_digits_are_ascii_only(self):
        self.o.offer(REPO, 5, SHA, [])
        self.assertEqual(self.h("approve \u0665"), "Not a command I know.")


if __name__ == "__main__":
    unittest.main()
