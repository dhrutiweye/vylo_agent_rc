"""Tests for review_prepare.py. A fake root-level `run` records argv; the owner's git archive is simulated by
writing a real tar, so extraction is real. Everything stays in a temp dir.

  python3 -m unittest tests.test_review_prepare      (from the bundle directory)
"""
import io
import subprocess
import json
import os
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "usr", "local", "lib", "claude-agent"))
import review_prepare as rp  # noqa: E402
from review_queue import Entry  # noqa: E402

SHA = "abcdef1234567890abcdef1234567890abcdef12"
OWNER_PREFIX = ["runuser", "-u", "dhrutiman", "--"]


def read(path):
    with open(path) as f:
        return f.read()


class FakeRun:
    def __init__(self, tmp, clone_exists=True, fail_on=None):
        self.tmp, self.calls, self.fail_on = tmp, [], fail_on

    def __call__(self, argv, stdin=None):
        self.calls.append(list(argv))
        joined = " ".join(argv)
        if self.fail_on and self.fail_on in joined:
            return 1, "SECRET OUTPUT"
        if argv[0] == "tar":
            return subprocess.run(argv).returncode, ""
        if "archive" in argv:
            out = [a for a in argv if a.startswith("--output=")][0].split("=", 1)[1]
            with tarfile.open(out, "w") as t:
                for name, data in (("src/App.java", b"class App {}"), (".github/ci.yml", b"x")):
                    ti = tarfile.TarInfo(name)
                    ti.size = len(data)
                    t.addfile(ti, io.BytesIO(data))
            return 0, ""
        if " diff " in " " + joined + " ":
            return 0, "diff --git a/x b/x\n"
        return 0, ""


class FakeGH:
    def pr_view(self, repo, n):
        return {"title": "VOIC-12 thing", "files": []}

    def checks(self, repo, sha):
        return [{"name": "build", "state": "success"}]


class FakeJira:
    def __init__(self):
        self.keys = []

    def context(self, key):
        self.keys.append(key)
        return {"key": key, "issue": {}, "parent": None, "frontend_subtasks": []}


def entry():
    return Entry(repo="WeyeTech/voiceLog", pr=5, sha=SHA, source="push", size=10)


class PrepareTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.root = os.path.join(self.td.name, "runs")
        os.makedirs(self.root)
        self.cache = os.path.join(self.td.name, "cache")
        os.makedirs(self.cache)
        p = mock.patch.object(rp, "CACHE_DIR", self.cache)
        p.start()
        self.addCleanup(p.stop)

    def go(self, run=None, gh=None, jira=None, **kw):
        run = run or FakeRun(self.td.name)
        d = rp.prepare(entry(), gh or FakeGH(), jira or FakeJira(), run, self.root, **kw)
        return d, run

    def test_run_dir_name_and_files(self):
        d, _ = self.go()
        self.assertEqual(d, os.path.join(self.root, "voiceLog-5-abcdef1"))
        self.assertEqual(json.loads(read(d + "/in/pr.json"))["title"], "VOIC-12 thing")
        self.assertEqual(json.loads(read(d + "/in/checks.json")), [{"name": "build", "state": "success"}])
        self.assertTrue(read(d + "/in/diff.patch").startswith("diff --git"))
        self.assertTrue(os.path.isdir(d + "/out"))

    def test_tree_is_archived_without_git_dir(self):
        d, run = self.go()
        self.assertTrue(os.path.isfile(d + "/in/src/src/App.java"))
        for _, dirs, files in os.walk(d + "/in/src"):
            self.assertNotIn(".git", dirs + files)
        self.assertEqual(os.listdir(self.cache), [])  # the tar is removed

    def test_fetch_is_run_as_owner(self):
        _, run = self.go()
        gitish = [c for c in run.calls if "git" in c]
        self.assertTrue(gitish)
        for c in gitish:
            self.assertEqual(c[:4], OWNER_PREFIX)
        fetch = [c for c in gitish if "fetch" in c][0]
        self.assertIn("+refs/pull/5/head:refs/review/5", fetch)
        self.assertIn("+refs/heads/master:refs/remotes/origin/master", fetch)

    def test_missing_clone_is_made_from_mirror_then_pointed_at_github(self):
        clone = os.path.join(self.cache, "voiceLog.git")
        self.assertFalse(os.path.isdir(clone))
        _, run = self.go()
        gits = [c[4:] for c in run.calls if c[:4] == OWNER_PREFIX and c[4] == "git"]
        self.assertEqual(gits[0], ["git", "clone", "--bare", "/srv/vylo/mirrors/voiceLog.git", clone])
        self.assertEqual(gits[1], ["git", "-C", clone, "remote", "set-url", "origin",
                                   "https://github.com/WeyeTech/voiceLog.git"])

    def test_existing_clone_is_not_recloned(self):
        os.makedirs(os.path.join(self.cache, "voiceLog.git"))
        _, run = self.go()
        self.assertFalse([c for c in run.calls if "clone" in c])

    def test_jira_context_lists_only_frontend_siblings(self):
        gh = FakeGH()
        jira = rp.Jira({"WE_ATLASSIAN_URL": "https://j", "WE_ATLASSIAN_USERNAME": "u", "WE_ATLASSIAN_TOKEN": "TOK"},
                       http=self.fake_http())
        ctx = jira.context("VOIC-12")
        self.assertEqual(ctx["key"], "VOIC-12")
        self.assertEqual(ctx["parent"]["key"], "VOIC-1")
        self.assertEqual(ctx["frontend_subtasks"],
                         [{"key": "VOIC-13", "labels": ["frontend"], "assignee": "Pri"},
                          {"key": "VOIC-14", "labels": ["frontend"], "assignee": None}])
        search = [u for u in self.urls if "search/jql" in u][0]
        self.assertIn("parent+%3D+VOIC-1+AND+labels+%3D+frontend", search.replace("%20", "+"))

    def fake_http(self):
        self.urls = []

        def http(url):
            self.urls.append(url)
            if "search/jql" in url:
                return {"issues": [
                    {"key": "VOIC-13", "fields": {"labels": ["frontend"], "assignee": {"displayName": "Pri"}}},
                    {"key": "VOIC-14", "fields": {"labels": ["frontend"], "assignee": None}}]}
            if "/issue/VOIC-12" in url:
                return {"key": "VOIC-12", "fields": {"summary": "s", "parent": {"key": "VOIC-1"}}}
            return {"key": "VOIC-1", "fields": {"summary": "parent"}}
        return http

    def test_jira_without_parent_has_no_subtasks_and_no_search(self):
        urls = []

        def http(url):
            urls.append(url)
            return {"key": "VOIC-12", "fields": {"summary": "s"}}
        ctx = rp.Jira({"WE_ATLASSIAN_URL": "https://j", "WE_ATLASSIAN_USERNAME": "u",
                       "WE_ATLASSIAN_TOKEN": "t"}, http).context("VOIC-12")
        self.assertEqual((ctx["parent"], ctx["frontend_subtasks"]), (None, []))
        self.assertEqual(len(urls), 1)

    def test_jira_from_file_parses_key_value_lines(self):
        p = os.path.join(self.td.name, "s.env")
        with open(p, "w") as f:
            f.write("# c\nWE_ATLASSIAN_URL=https://j\nexport WE_ATLASSIAN_TOKEN='tok'\nWE_ATLASSIAN_USERNAME=u\n")
        j = rp.Jira.from_file(p, http=lambda u: {})
        self.assertEqual(j.env["WE_ATLASSIAN_TOKEN"], "tok")
        self.assertEqual(j.env["WE_ATLASSIAN_URL"], "https://j")

    def test_jira_error_never_contains_token(self):
        def http(url):
            raise OSError("boom TOK")
        j = rp.Jira({"WE_ATLASSIAN_URL": "https://j", "WE_ATLASSIAN_USERNAME": "u", "WE_ATLASSIAN_TOKEN": "TOK"}, http)
        with self.assertRaises(rp.PrepareError) as cm:
            j.context("VOIC-1")
        self.assertNotIn("TOK", str(cm.exception))

    def test_key_comes_from_title_and_jira_json_is_written(self):
        jira = FakeJira()
        d, _ = self.go(jira=jira)
        self.assertEqual(jira.keys, ["VOIC-12"])
        self.assertEqual(json.loads(read(d + "/in/jira.json"))["key"], "VOIC-12")

    def test_no_voic_key_gives_empty_jira(self):
        class GH(FakeGH):
            def pr_view(self, repo, n):
                return {"title": "NOVOIC-1 fix VOIC-x"}
        jira = FakeJira()
        d, _ = self.go(gh=GH(), jira=jira)
        self.assertEqual(jira.keys, [])
        self.assertEqual(json.loads(read(d + "/in/jira.json")), {})

    def test_out_dir_is_owned_by_review_user(self):
        d, run = self.go()
        self.assertIn(["chown", "dhrutiman-review:dhrutiman-review", d + "/out"], run.calls)
        self.assertIn(["chmod", "700", d + "/out"], run.calls)
        self.assertIn(["chown", "-R", "root:dhrutiman-review", d], run.calls)
        self.assertIn(["chmod", "-R", "u=rwX,g=rX,o=", d], run.calls)
        # the out/ ownership comes last so the recursive pass on the folder cannot undo it
        self.assertLess(run.calls.index(["chmod", "-R", "u=rwX,g=rX,o=", d]),
                        run.calls.index(["chown", "dhrutiman-review:dhrutiman-review", d + "/out"]))

    def test_existing_run_dir_is_replaced(self):
        stale = os.path.join(self.root, "voiceLog-5-abcdef1", "in")
        os.makedirs(stale)
        with open(stale + "/old.txt", "w") as f:
            f.write("x")
        d, _ = self.go()
        self.assertFalse(os.path.exists(d + "/in/old.txt"))

    def test_failed_command_raises_without_leaking_output(self):
        for fail in ("fetch", "archive", " diff "):
            with self.assertRaises(rp.PrepareError) as cm:
                self.go(run=FakeRun(self.td.name, fail_on=fail))
            self.assertNotIn("SECRET", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
