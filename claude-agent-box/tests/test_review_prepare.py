"""Tests for review_prepare.py. A fake root-level `run` records argv; the owner's git archive is simulated by
writing a real tar, so extraction is real. Everything stays in a temp dir.

  python3 -m unittest tests.test_review_prepare      (from the bundle directory)
"""
import io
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
    def __init__(self, fail_on=None):
        self.calls, self.stdins, self.fail_on = [], [], fail_on

    def __call__(self, argv, stdin=None):
        self.calls.append(list(argv))
        self.stdins.append(stdin)
        joined = " ".join(argv)
        if self.fail_on and self.fail_on in joined:
            return 1, "SECRET OUTPUT"
        if "archive" in argv:
            out = [a for a in argv if a.startswith("--output=")][0].split("=", 1)[1]
            with tarfile.open(out, "w") as t:
                for name, data in (("src/App.java", b"class App {}"), (".github/ci.yml", b"x"),
                                   (".claude/settings.json", b"{\"hooks\":{}}"), (".mcp.json", b"{}"),
                                   ("CLAUDE.md", b"repo notes")):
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

    def go(self, run=None, gh=None, jira=None, **kw):
        run = run or FakeRun()
        d = rp.prepare(entry(), gh or FakeGH(), jira or FakeJira(), run, self.root, cache_dir=self.cache, **kw)
        return d, run

    def test_unreadable_checks_are_noted_not_fatal(self):
        import review_github
        class NoChecks(FakeGH):
            def checks(self, repo, sha):
                raise review_github.GitHubError("command failed (rc=1): gh api repos/x")
        d, _ = self.go(gh=NoChecks())
        self.assertEqual(json.loads(read(d + "/in/checks.json")),
                         {"unavailable": "the box's GitHub token cannot read CI checks"})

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

    def test_pr_claude_config_is_moved_out_of_the_tree(self):
        d, _ = self.go()
        self.assertFalse(os.path.exists(d + "/in/src/.claude"))
        self.assertFalse(os.path.exists(d + "/in/src/.mcp.json"))
        self.assertEqual(read(d + "/in/pr-claude/.claude/settings.json"), '{"hooks":{}}')
        self.assertEqual(read(d + "/in/pr-claude/.mcp.json"), "{}")
        self.assertEqual(read(d + "/in/src/CLAUDE.md"), "repo notes")   # repo context stays readable

    def test_links_txt_is_written_beside_the_tree(self):
        d, _ = self.go()
        self.assertEqual(read(d + "/in/links.txt"), "")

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
        mirrors = os.path.join(self.root, "mirrors")
        os.makedirs(os.path.join(mirrors, "voiceLog.git"))
        with mock.patch.object(rp, "MIRRORS", mirrors):
            _, run = self.go()
        gits = [c[4:] for c in run.calls if c[:4] == OWNER_PREFIX and c[4] == "git"]
        self.assertEqual(gits[0], ["git", "clone", "--bare", mirrors + "/voiceLog.git", clone])
        self.assertEqual(gits[1], ["git", "-C", clone, "remote", "set-url", "origin",
                                   "https://github.com/WeyeTech/voiceLog.git"])

    def test_repo_without_a_mirror_is_cloned_from_github(self):
        clone = os.path.join(self.cache, "voiceLog.git")
        with mock.patch.object(rp, "MIRRORS", os.path.join(self.root, "no-mirrors")):
            _, run = self.go()
        gits = [c[4:] for c in run.calls if c[:4] == OWNER_PREFIX and c[4] == "git"]
        self.assertEqual(gits[0], ["git", "clone", "--bare", "https://github.com/WeyeTech/voiceLog.git", clone])

    def test_existing_clone_is_not_recloned(self):
        os.makedirs(os.path.join(self.cache, "voiceLog.git"))
        _, run = self.go()
        self.assertFalse([c for c in run.calls if "clone" in c])
        self.assertTrue([c for c in run.calls if "fetch" in c])

    def test_cache_dir_defaults_to_the_owners_home(self):
        run = FakeRun(fail_on="archive")  # stop before anything is extracted; the earlier argv are what matter
        with mock.patch.object(rp.os.path, "isdir", return_value=True):
            with self.assertRaises(rp.PrepareError):
                rp.prepare(entry(), FakeGH(), FakeJira(), run, self.root, owner="alice")
        fetch = [c for c in run.calls if "fetch" in c][0]
        self.assertEqual(fetch[:4], ["runuser", "-u", "alice", "--"])
        self.assertIn("/home/alice/.cache/review-src/voiceLog.git", fetch)

    def test_export_attributes_are_overridden_in_the_clone(self):
        _, run = self.go()
        clone = os.path.join(self.cache, "voiceLog.git")
        i = run.calls.index(OWNER_PREFIX + ["tee", clone + "/info/attributes"])
        self.assertEqual(run.stdins[i], "* -export-ignore -export-subst\n")
        self.assertLess(i, [n for n, c in enumerate(run.calls) if "archive" in c][0])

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

    def test_jira_unexpected_shape_is_PrepareError(self):
        j = rp.Jira({"WE_ATLASSIAN_URL": "https://j", "WE_ATLASSIAN_USERNAME": "u", "WE_ATLASSIAN_TOKEN": "t"},
                    lambda url: {"fields": {"parent": {"id": "1"}}})
        with self.assertRaises(rp.PrepareError):
            j.context("VOIC-1")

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

    def test_voicelog_master_is_extracted_from_the_mirror_as_owner(self):
        d, run = self.go(voicelog_master=True)
        arch = [c for c in run.calls if "archive" in c and "refs/heads/master" in c]
        self.assertEqual(len(arch), 1)
        self.assertEqual(arch[0][:4], OWNER_PREFIX)
        self.assertIn("/srv/vylo/mirrors/voiceLog.git", arch[0])
        self.assertTrue(os.path.isfile(d + "/in/voicelog-master/src/App.java"))
        self.assertEqual(os.listdir(self.cache), [])   # tar removed
        # same ownership pass as in/src: it is inside run_dir, which is chowned and chmodded recursively afterwards
        self.assertIn(["chown", "-R", "root:dhrutiman-review", d], run.calls)

    def test_no_voicelog_master_by_default(self):
        d, run = self.go()
        self.assertFalse(os.path.exists(d + "/in/voicelog-master"))
        self.assertFalse([c for c in run.calls if "refs/heads/master" in c])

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
                self.go(run=FakeRun(fail_on=fail))
            self.assertNotIn("SECRET", str(cm.exception))


def make_tar(path, members):
    """members: (name, kind, data_or_target). kind: file | sym | hard | dev | fifo | dir."""
    with tarfile.open(path, "w") as t:
        for name, kind, extra in members:
            ti = tarfile.TarInfo(name)
            if kind == "file":
                ti.size = len(extra)
                ti.mode = 0o4755
                ti.uid = 1234
                t.addfile(ti, io.BytesIO(extra))
                continue
            ti.mode = 0o755
            ti.type = {"sym": tarfile.SYMTYPE, "hard": tarfile.LNKTYPE, "dev": tarfile.CHRTYPE,
                       "fifo": tarfile.FIFOTYPE, "dir": tarfile.DIRTYPE}[kind]
            if kind in ("sym", "hard"):
                ti.linkname = extra
            t.addfile(ti)


class ExtractTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.dest = os.path.join(self.td.name, "dest")
        os.makedirs(self.dest)
        self.outside = os.path.join(self.td.name, "outside")
        os.makedirs(self.outside)
        self.tar = os.path.join(self.td.name, "t.tar")

    def paths(self):
        # run both the stdlib "data" filter (where it exists) and our own check
        yield "data_filter", mock.patch.object(rp.tarfile, "data_filter", rp.tarfile.data_filter, create=True)
        yield "fallback", mock.patch.object(rp.tarfile, "data_filter", None, create=True)

    def refused(self, members, secret_target=None, fallback_only=False):
        make_tar(self.tar, members)
        for label, patch in self.paths():
            if fallback_only and label == "data_filter":
                continue  # the stdlib filter confines an absolute name under dest instead of refusing it
            with self.subTest(label), patch:
                with self.assertRaises(rp.PrepareError) as cm:
                    rp.extract_tree(self.tar, self.dest)
                if secret_target:
                    self.assertNotIn(secret_target, str(cm.exception))
                self.assertEqual(os.listdir(self.outside), [])

    def test_absolute_and_dotdot_names_are_refused(self):
        self.refused([("/etc/x", "file", b"p")], fallback_only=True)
        self.refused([("a/../../x", "file", b"p")])

    def test_devices_and_fifos_are_refused(self):
        self.refused([("d", "dev", None)])
        self.refused([("f", "fifo", None)])

    def extract_each(self, members):
        """Extract on both paths; yields (label, dest, links) with dest fresh per path."""
        make_tar(self.tar, members)
        for label, patch in self.paths():
            dest = os.path.join(self.dest, label)
            os.makedirs(dest)
            with self.subTest(label), patch:
                yield label, dest, rp.extract_tree(self.tar, dest)

    def no_links_under(self, dest):
        for d, dirs, files in os.walk(dest):
            for n in dirs + files:
                self.assertFalse(os.path.islink(os.path.join(d, n)), n)

    def test_link_chain_bypass_creates_no_link_and_writes_nothing_outside(self):
        for _, dest, links in self.extract_each([
                ("a", "sym", "."), ("c", "sym", "a/.."), ("e", "sym", "c/.."), ("e/x", "file", b"pwn")]):
            self.no_links_under(dest)
            self.assertEqual(os.listdir(self.outside), [])
            self.assertEqual(os.listdir(self.dest).count("x"), 0)
            self.assertEqual(links, ["a -> .", "c -> a/..", "e -> c/.."])

    def test_symlink_then_file_is_skipped_and_listed(self):
        for _, dest, links in self.extract_each([("x", "sym", self.outside), ("x/y", "file", b"pwn")]):
            self.no_links_under(dest)
            self.assertEqual(os.listdir(self.outside), [])
            self.assertEqual(links, ["x -> " + self.outside])

    def test_hardlink_to_outside_path_is_skipped_and_listed(self):
        for _, dest, links in self.extract_each([("h", "hard", "/etc/passwd"), ("ok", "file", b"1")]):
            self.assertFalse(os.path.lexists(dest + "/h"))
            self.assertEqual(links, ["h -> /etc/passwd"])
            self.assertEqual(read(dest + "/ok"), "1")

    def test_normal_archive_with_in_tree_symlink_extracts_files_and_lists_link(self):
        for _, dest, links in self.extract_each([
                ("src", "dir", None), ("src/A.java", "file", b"class A {}"), ("link", "sym", "src/A.java")]):
            self.assertEqual(read(dest + "/src/A.java"), "class A {}")
            self.assertFalse(os.path.lexists(dest + "/link"))
            self.assertEqual(links, ["link -> src/A.java"])
            self.assertEqual(os.stat(dest + "/src/A.java").st_mode & 0o7000, 0)
            if os.geteuid() != 0:
                self.assertEqual(os.stat(dest + "/src/A.java").st_uid, os.geteuid())


if __name__ == "__main__":
    unittest.main()
