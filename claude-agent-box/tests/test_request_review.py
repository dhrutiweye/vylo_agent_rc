"""request-review: leaves a review request in the outbox; agent_outbox.write_review / take validate it."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "usr", "local", "bin", "request-review")
sys.path.insert(0, os.path.join(HERE, "..", "usr", "local", "lib", "claude-agent"))
import agent_outbox  # noqa: E402


class RequestReviewCli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = self.tmp.name
        self.addCleanup(self.tmp.cleanup)

    def run_script(self, args):
        return subprocess.run([sys.executable, "-I", SCRIPT] + args, capture_output=True, text=True,
                              env=dict(os.environ, HOME=self.home), timeout=30)

    def outbox(self):
        d = os.path.join(self.home, ".claude", "outbox")
        out = []
        for n in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            if n.endswith(".json") and not n.startswith("."):
                with open(os.path.join(d, n)) as f:
                    out.append(json.load(f))
        return out

    def test_request_review_cli_writes_outbox_kind_review(self):
        r = self.run_script(["dhrutiman", "https://github.com/WeyeTech/voiceLog/pull/749/files#diff"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "Asked dhrutiman's agent to review WeyeTech/voiceLog#749. Your OK is needed in "
                                           "Chat first; the answer arrives in your Chat DM.")
        [m] = self.outbox()
        self.assertEqual((m["kind"], m["to"], m["repo"], m["pr"]), ("review", "dhrutiman", "WeyeTech/voiceLog", 749))

    def test_short_form(self):
        r = self.run_script(["dhrutiman", "WeyeTech/voiceLog#12"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.outbox()[0]["pr"], 12)

    def test_bad_input_is_exit_2_with_usage(self):
        for args in ([], ["dhrutiman"], ["dhrutiman", "voiceLog#1"], ["dhrutiman", "https://example.com/a/b/pull/1"],
                     ["dhrutiman", "WeyeTech/voiceLog#0"], ["dhrutiman", "a/b#1", "extra"]):
            r = self.run_script(args)
            self.assertEqual(r.returncode, 2, args)
            self.assertIn("usage", r.stderr.lower())
        self.assertEqual(self.outbox(), [])


class OutboxReview(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = self.tmp.name
        self.addCleanup(self.tmp.cleanup)

    def drop(self, **fields):
        d = os.path.join(self.home, ".claude", "outbox")
        os.makedirs(d, exist_ok=True)
        n = "%010d-%08x.json" % (len(os.listdir(d)) + 1, len(os.listdir(d)))
        with open(os.path.join(d, n), "w") as f:
            json.dump(dict({"v": 1, "kind": "review", "to": "dhrutiman", "repo": "a/b", "pr": 3, "text": "x", "ts": 1}, **fields), f)

    def test_write_review_then_take(self):
        agent_outbox.write_review(self.home, "dhrutiman", "WeyeTech/voiceLog", 749)
        [m] = agent_outbox.take(self.home, os.getuid())
        self.assertEqual((m["kind"], m["to"], m["repo"], m["pr"]), ("review", "dhrutiman", "WeyeTech/voiceLog", 749))

    def test_write_review_rejects_bad_values(self):
        for args in (("bad name!", "a/b", 1), ("dhrutiman", "ab", 1), ("dhrutiman", "a/b", 0), ("dhrutiman", "a/b", "x")):
            with self.assertRaises(ValueError):
                agent_outbox.write_review(self.home, *args)

    def test_take_drops_invalid_review_messages(self):
        for bad in ({"to": 5}, {"repo": "nope"}, {"pr": 0}, {"pr": "7"}, {"pr": True}, {"to": "bad name!"}):
            self.drop(**bad)
        self.drop()
        got = agent_outbox.take(self.home, os.getuid())
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["kind"], "review")


if __name__ == "__main__":
    unittest.main()
