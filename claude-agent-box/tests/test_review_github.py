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

    def __call__(self, argv):
        self.calls.append(list(argv))
        joined = " ".join(argv)
        for key, out in self.answers.items():
            if key in joined:
                return 0, json.dumps(out)
        return 1, ""


class GitHubTests(unittest.TestCase):
    def test_post_review_pins_commit_and_never_puts_body_on_argv(self):
        seen = {}

        def run(argv):
            seen["argv"] = list(argv)
            arg = [a for a in argv if a.startswith("body=@")][0]
            path = arg[len("body=@"):]
            seen["path"] = path
            seen["mode"] = os.stat(path).st_mode & 0o777
            with open(path) as f:
                seen["content"] = f.read()
            return 0, "{}"

        secret = "SECRET REVIEW TEXT"
        rg.GitHub(run, OWNER).post_review(REPO, 779, "abc123", "REQUEST_CHANGES", secret)
        argv = seen["argv"]
        self.assertIn("commit_id=abc123", argv)
        self.assertIn("event=REQUEST_CHANGES", argv)
        self.assertNotIn(secret, " ".join(argv))
        self.assertIn("repos/%s/pulls/779/reviews" % REPO, argv)
        self.assertEqual(seen["content"], secret)
        self.assertEqual(seen["mode"], 0o600)
        self.assertFalse(os.path.exists(seen["path"]), "temp body file must be deleted")

    def test_post_review_deletes_file_on_error_and_rejects_bad_event(self):
        seen = {}

        def run(argv):
            seen["path"] = [a for a in argv if a.startswith("body=@")][0][6:]
            return 1, "boom"
        with self.assertRaises(rg.GitHubError):
            rg.GitHub(run, OWNER).post_review(REPO, 1, "s", "COMMENT", "b")
        self.assertFalse(os.path.exists(seen["path"]))
        with self.assertRaises(ValueError):
            rg.GitHub(run, OWNER).post_review(REPO, 1, "s", "DISMISS", "b")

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
        self.assertEqual(q, "search/issues?q=is:pr is:open draft:false review-requested:%s repo:%s base:master"
                         % (OWNER, REPO))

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

    def test_nonzero_rc_raises_GitHubError(self):
        gh = rg.GitHub(lambda argv: (1, '{"message":"secret body"}'), OWNER)
        with self.assertRaises(rg.GitHubError) as cm:
            gh.pr(REPO, 1)
        self.assertNotIn("secret body", str(cm.exception))
        self.assertIn("gh api", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
