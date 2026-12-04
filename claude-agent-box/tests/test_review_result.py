"""Tests for reading the review result and the text built from it (review_result.py). No network.

  python3 -m unittest tests.test_review_result     (from the bundle directory)
"""
import json
import os
import re
import sys
import tempfile
import unittest

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "usr", "local", "lib", "claude-agent"))
import review_queue as rq  # noqa: E402
import review_result as rr  # noqa: E402

REVIEW_DIR = os.path.join(HERE, "..", "usr", "local", "share", "claude-agent", "review")
SHA = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
PR = {"title": "Add folder rules", "author": "priyanshu"}


def good(**kw):
    r = {"sha": SHA, "verdict": "clean", "ran_on_stack": False, "not_run_reason": "stack not enabled yet",
         "blockers": [], "decisions": [], "suggestions": [],
         "contract": {"breaking": [], "additive": [], "frontend_owner": None},
         "review_body": "@priyanshu looks good.", "report_path": "/x/out/report.md"}
    r.update(kw)
    return r


def entry():
    return rq.Entry(repo="WeyeTech/voiceLog", pr=749, sha=SHA, source="push", size=10)


class TestLoad(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.run = self.tmp.name
        os.mkdir(os.path.join(self.run, "out"))
        self.path = os.path.join(self.run, "out", "result.json")
        self.uid = os.getuid()

    def write(self, obj):
        with open(self.path, "w") as f:
            f.write(obj if isinstance(obj, str) else json.dumps(obj))

    def refused(self, why=None, uid=None):
        with self.assertRaises(rr.BadResult) as cm:
            rr.load(self.run, self.uid if uid is None else uid, SHA)
        if why:
            self.assertIn(why, str(cm.exception))

    def test_good_result_loads(self):
        self.write(good())
        self.assertEqual(rr.load(self.run, self.uid, SHA)["verdict"], "clean")

    def test_missing_file_is_refused(self):
        self.refused()

    def test_symlink_is_refused(self):
        real = os.path.join(self.run, "real.json")
        with open(real, "w") as f:
            json.dump(good(), f)
        os.symlink(real, self.path)
        self.refused()

    def test_oversized_is_refused(self):
        self.write(good(review_body="x" * 300000))
        self.refused()

    def test_wrong_owner_is_refused(self):
        self.write(good())
        self.refused(uid=self.uid + 1)

    def test_wrong_sha_is_refused(self):
        self.write(good(sha="f" * 40))
        self.refused("wrong sha")

    def test_malformed_is_refused(self):
        self.write("{not json")
        self.refused()
        self.write("[1]")
        self.refused()

    def test_blocked_without_blockers_is_refused(self):
        self.write(good(verdict="blocked"))
        self.refused()

    def test_blockers_with_clean_verdict_is_refused(self):
        self.write(good(blockers=[{"title": "t", "detail": "d"}]))
        self.refused()

    def test_missing_reason_when_not_run_is_refused(self):
        self.write(good(not_run_reason=None))
        self.refused()
        self.write(good(not_run_reason=""))
        self.refused()

    def test_titles_up_to_120_characters_load(self):
        # The schema and UNATTENDED.md allow 120; #780 and #787 were refused at 105 and 110 because the Chat
        # bullet length (100) used to share this limit's name and replaced it.
        self.write(good(verdict="blocked", blockers=[{"title": "b" * 120, "detail": "d"}],
                        decisions=[{"title": "d" * 110, "question": "q"}]))
        self.assertEqual(rr.load(self.run, self.uid, SHA)["blockers"][0]["title"], "b" * 120)
        self.write(good(verdict="blocked", blockers=[{"title": "b" * 121, "detail": "d"}]))
        self.refused("blockers title is over 120 characters")

    def test_ran_on_stack_needs_no_reason(self):
        self.write(good(ran_on_stack=True, not_run_reason=None))
        self.assertTrue(rr.load(self.run, self.uid, SHA)["ran_on_stack"])

    def test_extra_key_is_refused(self):
        self.write(good(sneaky=1))
        self.refused()

    def test_missing_key_and_wrong_types_are_refused(self):
        r = good(); del r["suggestions"]
        self.write(r); self.refused()
        self.write(good(ran_on_stack="no")); self.refused()
        self.write(good(verdict="maybe")); self.refused()
        self.write(good(review_body="")); self.refused()
        self.write(good(decisions=[{"title": "t" * 121, "question": "q"}])); self.refused()
        self.write(good(blockers=[{"title": "t"}], verdict="blocked")); self.refused()
        self.write(good(contract={"breaking": [], "additive": []})); self.refused()

    def test_missing_out_dir_is_refused(self):
        os.rmdir(os.path.join(self.run, "out")) if not os.path.exists(self.path) else None
        self.refused("out folder")

    def test_open_user_dir_failure_is_refused(self):
        self.write(good())
        orig = rr.agent_outbox.open_user_dir
        rr.agent_outbox.open_user_dir = lambda *a, **k: (_ for _ in ()).throw(PermissionError("x"))
        self.addCleanup(setattr, rr.agent_outbox, "open_user_dir", orig)
        self.refused("out folder")

    def test_non_string_sha_is_refused(self):
        self.write(good(sha=123))
        self.refused("sha")

    def test_reason_never_carries_file_content(self):
        self.write(good(sneaky="SECRET-TOKEN"))
        with self.assertRaises(rr.BadResult) as cm:
            rr.load(self.run, self.uid, SHA)
        self.assertNotIn("SECRET-TOKEN", str(cm.exception))


class TestReviewBody(unittest.TestCase):
    def test_short_body_is_unchanged(self):
        self.assertEqual(rr.review_body(good()), "@priyanshu looks good.")

    def test_review_body_truncates_at_60000(self):
        out = rr.review_body(good(review_body="x" * 70000))
        self.assertEqual(len(out), 60000)
        self.assertTrue(out.endswith("… (truncated, full report on the box)"))

    def test_exactly_60000_is_kept(self):
        self.assertEqual(len(rr.review_body(good(review_body="y" * 60000))), 60000)


def decs(n, long=False):
    return [{"title": "Decision %d" % i, "question": ("why " * 60 if long else "why?")} for i in range(1, n + 1)]


LINK = "https://github.com/WeyeTech/voiceLog/pull/749#pullrequestreview-1"


class TestChatText(unittest.TestCase):
    """The note is Markdown (Chat's default for the bot): "  \n" is a line break, a bare "\n" would show as a space."""

    def test_clean_copy_exact(self):
        r = good(ran_on_stack=True, not_run_reason=None,
                 decisions=[{"title": "New collection", "question": "is it needed?"},
                            {"title": "Flag default", "question": "on or off?"}])
        self.assertEqual(rr.chat_text(entry(), PR, r, False, link=LINK, report=".cache/pr-reviews/x/report.md"),
                         "**#749 Add folder rules** (by priyanshu)  \n"
                         "Clean at a1b2c3d · ran on the stack  \n"
                         "**Decisions for you:**\n"
                         "1. New collection\n"
                         "2. Flag default\n"
                         "\n"
                         "Report: ~/.cache/pr-reviews/x/report.md  \n"
                         'Approving merges it. Reply "approve 749"  \n'
                         "[Full review](" + LINK + ")")

    def test_blocked_copy_exact_titles_only(self):
        r = good(verdict="blocked", blockers=[{"title": "Red CI", "detail": "make verify fails"},
                                              {"title": "No ownership test", "detail": "GET /x/{id}"}])
        out = rr.chat_text(entry(), PR, r, False, link=LINK)
        self.assertEqual(out,
                         "**#749 Add folder rules** (by priyanshu)  \n"
                         "Changes requested at a1b2c3d · not run: stack not enabled yet  \n"
                         "**Blockers:**\n"
                         "1. Red CI\n"
                         "2. No ownership test\n"
                         "\n"
                         'If a blocker is wrong, reply "approve 749"  \n'
                         "[Full review](" + LINK + ")")
        self.assertNotIn("make verify fails", out)   # the detail is behind the link

    def test_clean_without_decisions_has_no_list(self):
        self.assertEqual(rr.chat_text(entry(), PR, good(), False, link=LINK),
                         "**#749 Add folder rules** (by priyanshu)  \n"
                         "Clean at a1b2c3d · not run: stack not enabled yet\n"
                         "\n"
                         'Approving merges it. Reply "approve 749"  \n'
                         "[Full review](" + LINK + ")")

    def test_every_line_that_must_stand_alone_ends_in_a_hard_break(self):
        r = good(verdict="blocked", blockers=[{"title": "Race", "detail": "d"}])
        out = rr.chat_text(entry(), PR, r, False, link=LINK, report=".cache/r.md")
        for line in out.split("\n"):
            alone = line and not line.startswith(("1.", "[Full review]")) and not line.endswith("**Blockers:**")
            if alone:
                self.assertTrue(line.endswith("  "), repr(line))

    def test_no_posted_review_no_link_line(self):
        out = rr.chat_text(entry(), PR, good(), False)
        self.assertNotIn("Full review", out)
        self.assertNotIn("github.com", out)
        self.assertTrue(out.endswith('Reply "approve 749"'))

    def test_own_pr_offers_nothing_to_approve(self):
        clean = rr.chat_text(entry(), PR, good(), False, own=True)
        self.assertNotIn("approve 749", clean)
        self.assertIn("your own PR, so there is nothing to approve", clean)
        r = good(verdict="blocked", blockers=[{"title": "Race", "detail": "two writers"}])
        blocked = rr.chat_text(entry(), PR, r, False, own=True)
        self.assertNotIn("approve 749", blocked)
        self.assertNotIn("Changes requested", blocked)
        self.assertIn("Blockers posted as a comment", blocked)
        self.assertIn("Would post: COMMENT", rr.chat_text(entry(), PR, r, True, own=True))

    def test_at_most_five_items_then_plus_k_more(self):
        out = rr.chat_text(entry(), PR, good(decisions=decs(40)), False)
        items = [l for l in out.splitlines() if re.match(r"\d+\. ", l)]
        self.assertEqual(items, ["%d. Decision %d" % (i, i) for i in range(1, 6)] + ["6. +35 more"])

    def test_each_line_is_short_and_one_line(self):
        r = good(verdict="blocked", not_run_reason="r" * 5000,
                 blockers=[{"title": "A\nB " + "x" * 500, "detail": "d"}])
        out = rr.chat_text(entry(), {"title": "t\n" * 300, "author": "a" * 5000}, r, False, link=LINK)
        lines = out.splitlines()
        self.assertEqual(len(lines), 7)            # title, verdict, label, 1 item, blank, reply, link
        self.assertTrue(all(len(l) <= 300 for l in lines))
        self.assertTrue(lines[3].startswith("1. A B x"))
        self.assertTrue(lines[3].endswith("…"))

    def test_dry_run_copy(self):
        clean = rr.chat_text(entry(), PR, good(), True, link=LINK)
        self.assertTrue(clean.startswith("[dry run] **#749 "))
        self.assertTrue(clean.endswith("  \nWould post: COMMENT"))
        self.assertNotIn("github.com", clean)
        r = good(verdict="blocked", blockers=[{"title": "t", "detail": "d"}])
        self.assertIn("Would post: REQUEST_CHANGES", rr.chat_text(entry(), PR, r, True))

    def test_always_under_the_chat_limit(self):
        out = rr.chat_text(entry(), PR, good(decisions=decs(400, long=True)), True)
        self.assertLessEqual(len(out), 3000)
        self.assertLessEqual(len(out.splitlines()), 13)


class TestUnattendedDoc(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(REVIEW_DIR, "result.schema.json")) as f:
            self.schema = json.load(f)
        with open(os.path.join(REVIEW_DIR, "UNATTENDED.md")) as f:
            self.md = f.read()

    def test_schema_keys_match_validator(self):
        self.assertEqual(set(self.schema["properties"]), set(rr.REQUIRED_KEYS))
        self.assertEqual(set(self.schema["required"]), set(rr.REQUIRED_KEYS))
        self.assertIs(self.schema["additionalProperties"], False)

    def test_unattended_md_names_result_path_and_schema_fields(self):
        named = set(re.findall(r"^- `([a-z_]+)`", self.md, re.M))
        self.assertEqual(named, set(self.schema["properties"]))
        self.assertIn("out/result.json", self.md)
        self.assertIn("out/report.md", self.md)

    def test_unattended_md_pins_this_phase(self):
        self.assertIn("stack not enabled yet", self.md)
        self.assertIn("Review could not complete", self.md)

    def test_unattended_md_requires_reason_when_not_run(self):
        blocks = [json.loads(b) for b in re.findall(r"```json\n(.*?)```", self.md, re.S)]
        off = [o for o in blocks if o["ran_on_stack"] is False]
        self.assertGreaterEqual(len(off), 2)
        for o in off:
            self.assertTrue((o["not_run_reason"] or "").strip())
        self.assertTrue(any(o["ran_on_stack"] is True and o["not_run_reason"] is None for o in blocks))
        with tempfile.TemporaryDirectory() as d:
            os.mkdir(os.path.join(d, "out"))
            with open(os.path.join(d, "out", "result.json"), "w") as f:
                json.dump(good(not_run_reason=None), f)
            with self.assertRaises(rr.BadResult):
                rr.load(d, os.getuid(), SHA)

    def test_unattended_md_names_stack_steps(self):
        for needle in ("pr-stack.sh up-dir", "down-all", "PR_STACK_PROJECT", "settings catalog unavailable",
                       "stack did not start:", "build failed:", "login.sh", "api.sh", "mongo.sh",
                       "make modules", "impact-playbook.md", "PR_REVIEW_WORK"):
            self.assertIn(needle, self.md)
        self.assertIn("Never use `dep-down.sh`", self.md)
        self.assertIn("PR_STACK_OFF_REASON", self.md)
        self.assertIn("no test stack for WeyeTech/AudioVerse", self.md)
        self.assertIn("Anything other than `prreview`", self.md)
        self.assertIn("only on `prreview-*` containers", self.md)
        for needle in ("`vylo-dev-*` become `prreview-*`", "`1808x` become `2808x`", "18090 becomes 28090",
                       "`baseline-dir` is **not available in this phase**", "reasoned",
                       "$PR_REVIEW_WORK/up.log", "must differ"):
            self.assertIn(needle, self.md)
        self.assertIn("nothing exercisable on the stack:", self.md)
        self.assertIn("pr-stack.sh down-all` before carrying on", self.md)
        self.assertIn("in/diff.patch", self.md)

    def test_an_example_in_the_doc_passes_the_validator(self):
        blocks = re.findall(r"```json\n(.*?)```", self.md, re.S)
        self.assertGreaterEqual(len(blocks), 2)
        for b in blocks:
            obj = json.loads(b)
            rr._validate(obj, obj["sha"])

    def test_fallback_example_is_the_could_not_complete_result(self):
        obj = json.loads(re.findall(r"```json\n(.*?)```", self.md, re.S)[-1])
        self.assertEqual(obj["verdict"], "blocked")
        self.assertEqual(obj["blockers"][0]["title"], "Review could not complete")
        self.assertEqual((obj["decisions"], obj["suggestions"]), ([], []))


if __name__ == "__main__":
    unittest.main()
