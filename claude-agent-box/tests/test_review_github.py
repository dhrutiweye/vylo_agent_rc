"""Tests for review_github.py. A fake `run` records argv and returns canned JSON; no network.

  python3 -m unittest tests.test_review_github      (from the bundle directory)
"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "usr", "local", "lib", "claude-agent"))
import review_github as rg  # noqa: E402

REPO = "WeyeTech/voiceLog"
OWNER = "dhrutiweye"


def pr_json(n, author="alice", draft=False, base="master", sha="sha%d", adds=10, dels=5, state="open", merged=False):
    return {"number": n, "state": state, "merged": merged, "draft": draft, "title": "PR %d" % n,
            "base": {"ref": base}, "user": {"login": author}, "head": {"sha": sha % n if "%d" in sha else sha},
            "additions": adds, "deletions": dels}


class Fake:
    """Answers by matching a substring of the joined argv; records every argv."""
    def __init__(self, answers):
        self.answers = answers
        self.calls = []
        self.body_seen = None

    def __call__(self, argv, stdin=None):
        self.calls.append(list(argv))
        joined = " ".join(argv)
        for key, out in self.answers.items():
            if key in joined:
                return 0, json.dumps(out)
        return 1, ""


class GitHubTests(unittest.TestCase):
    def test_post_review_pins_commit_and_never_puts_body_on_argv(self):
        seen = {}

        def run(argv, stdin=None):
            seen["argv"], seen["stdin"] = list(argv), stdin
            return 0, "{}"

        secret = "SECRET REVIEW TEXT"
        rg.GitHub(run, OWNER).post_review(REPO, 779, "abc123", "REQUEST_CHANGES", secret)
        argv = seen["argv"]
        self.assertIn("commit_id=abc123", argv)
        self.assertIn("event=REQUEST_CHANGES", argv)
        self.assertIn("body=@-", argv)
        self.assertNotIn(secret, " ".join(argv))
        self.assertIn("repos/%s/pulls/779/reviews" % REPO, argv)
        self.assertEqual(seen["stdin"], secret)

    def test_post_review_returns_the_posted_reviews_link(self):
        url = "https://github.com/%s/pull/779#pullrequestreview-9" % REPO
        gh = rg.GitHub(lambda argv, stdin=None: (0, json.dumps({"id": 9, "html_url": url})), OWNER)
        self.assertEqual(gh.post_review(REPO, 779, "abc", "COMMENT", "b"), url)
        for answer in ("{}", "not json", "[]", json.dumps({"html_url": "javascript:alert(1)"})):
            gh = rg.GitHub(lambda argv, stdin=None, a=answer: (0, a), OWNER)
            self.assertIsNone(gh.post_review(REPO, 779, "abc", "COMMENT", "b"), answer)

    def test_post_review_rejects_bad_event_and_error_raises(self):
        gh = rg.GitHub(lambda argv, stdin=None: (1, "boom"), OWNER)
        with self.assertRaises(ValueError):
            gh.post_review(REPO, 1, "s", "DISMISS", "b")
        with self.assertRaises(rg.GitHubError):
            gh.post_review(REPO, 1, "s", "COMMENT", "b")

    def test_requested_filters_drafts_own_prs_and_non_master(self):
        fake = Fake({
            "search/issues": {"items": [{"number": 1}, {"number": 2}, {"number": 3}, {"number": 4}, {"number": 5}]},
            "pulls/1": pr_json(1, adds=100, dels=20),
            "pulls/2": pr_json(2, draft=True),
            "pulls/3": pr_json(3, author=OWNER),
            "pulls/4": pr_json(4, base="stage"),
            "pulls/5": pr_json(5, author="bob", adds=1, dels=2),
        })
        out = rg.GitHub(fake, OWNER).requested(REPO)
        self.assertEqual([p["number"] for p in out], [1, 5])
        self.assertEqual(out[0], {"number": 1, "head_sha": "sha1", "author": "alice", "draft": False,
                                  "base": "master", "size": 120, "title": "PR 1"})
        q = [a for a in fake.calls[0] if "search/issues" in a][0]
        # user-review-requested: only a request naming the owner. review-requested also matches a team the owner
        # is in, and CODEOWNERS asks the Vylo_reviewer team on every PR, so every PR looked like a request.
        self.assertEqual(q, "search/issues?q=is%3Apr+is%3Aopen+draft%3Afalse+user-review-requested%3Adhrutiweye"
                            "+repo%3AWeyeTech%2FvoiceLog+base%3Amaster")

    def test_pr_maps_fields(self):
        fake = Fake({"pulls/7": pr_json(7, state="closed", merged=True, adds=3, dels=4)})
        p = rg.GitHub(fake, OWNER).pr(REPO, 7)
        self.assertEqual(p, {"state": "closed", "merged": True, "draft": False, "base": "master",
                             "author": "alice", "head_sha": "sha7", "title": "PR 7", "size": 7})

    def test_checks_state_is_conclusion_when_completed_else_status(self):
        fake = Fake({"check-runs": {"check_runs": [
            {"name": "a", "status": "completed", "conclusion": "success"},
            {"name": "b", "status": "in_progress", "conclusion": None}]}})
        self.assertEqual(rg.GitHub(fake, OWNER).checks(REPO, "abc"),
                         [{"name": "a", "state": "success"}, {"name": "b", "state": "in_progress"}])
        self.assertIn("repos/%s/commits/abc/check-runs" % REPO, fake.calls[0])

    def test_has_review_at_matches_login_and_sha(self):
        fake = Fake({"pulls/9/reviews": [
            {"user": {"login": "bob"}, "commit_id": "abc"},
            {"user": {"login": OWNER}, "commit_id": "old"}]})
        gh = rg.GitHub(fake, OWNER)
        self.assertFalse(gh.has_review_at(REPO, 9, "abc"))
        self.assertTrue(gh.has_review_at(REPO, 9, "old"))
        self.assertIn("--paginate", fake.calls[0])

    def test_review_at_gives_the_newest_matching_reviews_link(self):
        u1 = "https://github.com/%s/pull/9#pullrequestreview-1" % REPO
        u2 = "https://github.com/%s/pull/9#pullrequestreview-2" % REPO
        fake = Fake({"pulls/9/reviews": [
            {"user": {"login": OWNER}, "commit_id": "abc", "html_url": u1},
            {"user": {"login": "bob"}, "commit_id": "abc", "html_url": "https://github.com/x#bob"},
            {"user": {"login": OWNER}, "commit_id": "abc", "html_url": u2},
            {"user": {"login": OWNER}, "commit_id": "abc", "state": "PENDING", "html_url": "https://github.com/x#draft"},
            {"user": {"login": OWNER}, "commit_id": "nolink"}]})
        gh = rg.GitHub(fake, OWNER)
        self.assertEqual(gh.review_at(REPO, 9, "abc"), u2)
        self.assertEqual(gh.review_at(REPO, 9, "nolink"), "")    # there, but GitHub gave no link
        self.assertIsNone(gh.review_at(REPO, 9, "other"))

    def test_has_review_at_ignores_pending_draft_review(self):
        fake = Fake({"pulls/9/reviews": [{"user": {"login": OWNER}, "commit_id": "abc", "state": "PENDING"}]})
        self.assertFalse(rg.GitHub(fake, OWNER).has_review_at(REPO, 9, "abc"))

    def test_pr_view_runs_gh_pr_view_with_the_fields_and_parses_json(self):
        fake = Fake({"pr view 7": {"title": "T", "files": []}})
        d = rg.GitHub(fake, OWNER).pr_view(REPO, 7)
        self.assertEqual(d, {"title": "T", "files": []})
        argv = fake.calls[0]
        self.assertEqual(argv[:6], ["gh", "pr", "view", "7", "--repo", REPO])
        self.assertEqual(argv[6], "--json")
        self.assertEqual(argv[7], "title,body,author,baseRefName,headRefName,headRefOid,files,additions,"
                                  "deletions,labels,state,reviews")

    def test_pr_view_bad_answer_raises_GitHubError(self):
        gh = rg.GitHub(lambda argv, stdin=None: (0, "nope"), OWNER)
        with self.assertRaises(rg.GitHubError):
            gh.pr_view(REPO, 7)

    def test_unexpected_answers_raise_GitHubError(self):
        for out in ("not json", "{}"):
            gh = rg.GitHub(lambda argv, stdin=None, o=out: (0, o), OWNER)
            with self.assertRaises(rg.GitHubError):
                gh.pr(REPO, 1)

    def test_nonzero_rc_raises_GitHubError(self):
        gh = rg.GitHub(lambda argv: (1, '{"message":"secret body"}'), OWNER)
        with self.assertRaises(rg.GitHubError) as cm:
            gh.pr(REPO, 1)
        self.assertNotIn("secret body", str(cm.exception))
        self.assertIn("gh api", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
