"""Tests for the review runner's settings loader (review_config.py). No network.

  python3 -m unittest tests.test_review_config     (from the bundle directory)
"""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "usr", "local", "lib", "claude-agent"))
import review_config as rc  # noqa: E402

SHIPPED = os.path.join(HERE, "..", "etc", "claude-code", "review-runner.env")


class TestLoad(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "r.env")

    def write(self, text):
        with open(self.path, "w") as f:
            f.write(text)
        return rc.load(self.path)

    def test_missing_file_gives_defaults(self):
        cfg = rc.load(os.path.join(self.tmp.name, "nope.env"))
        self.assertEqual(cfg["REVIEW_POLL_SECONDS"], 1800)
        self.assertIs(cfg["REVIEW_DRY_RUN"], True)
        self.assertEqual(cfg["REVIEW_REPOS"], ["WeyeTech/voiceLog"])
        self.assertEqual(cfg["REVIEW_USER"], "dhrutiman-review")

    def test_reviews_default_to_opus_high_effort(self):
        cfg = rc.load(os.path.join(self.tmp.name, "none.env")) if hasattr(self, "tmp") else rc.load("/nonexistent/x.env")
        self.assertEqual((cfg["REVIEW_MODEL"], cfg["REVIEW_EFFORT"]), ("opus", "high"))

    def test_types(self):
        cfg = self.write("# c\n\nREVIEW_POLL_SECONDS=60\nREVIEW_MAX_TURNS=5\nREVIEW_MEMORY_MAX=3G\nREVIEW_DRY_RUN=no\n")
        self.assertEqual(cfg["REVIEW_POLL_SECONDS"], 60)
        self.assertEqual(cfg["REVIEW_MAX_TURNS"], 5)
        self.assertEqual(cfg["REVIEW_MEMORY_MAX"], "3G")
        self.assertIs(cfg["REVIEW_DRY_RUN"], False)

    def test_stack_settings_default_off_with_int_gates(self):
        cfg = rc.load(os.path.join(self.tmp.name, "nope.env"))
        self.assertIs(cfg["REVIEW_STACK"], False)
        self.assertEqual((cfg["REVIEW_MIN_MEM_GB"], cfg["REVIEW_MIN_DISK_GB"]), (6, 10))
        cfg = self.write("REVIEW_STACK=1\nREVIEW_MIN_MEM_GB=8\nREVIEW_MIN_DISK_GB=20\n")
        self.assertIs(cfg["REVIEW_STACK"], True)
        self.assertEqual((cfg["REVIEW_MIN_MEM_GB"], cfg["REVIEW_MIN_DISK_GB"]), (8, 20))
        for v in ("true", "YES"):
            self.assertIs(self.write("REVIEW_STACK=%s\n" % v)["REVIEW_STACK"], True)
        self.assertIs(self.write("REVIEW_STACK=0\n")["REVIEW_STACK"], False)
        self.assertEqual(self.write("REVIEW_MIN_MEM_GB=lots\n")["REVIEW_MIN_MEM_GB"], 6)

    def test_dry_run_truthy_values(self):
        for v in ("1", "true", "YES"):
            self.assertIs(self.write("REVIEW_DRY_RUN=%s\n" % v)["REVIEW_DRY_RUN"], True)

    def test_repos_split_and_stripped(self):
        cfg = self.write("REVIEW_REPOS=A/b , C/d,E/f\n")
        self.assertEqual(cfg["REVIEW_REPOS"], ["A/b", "C/d", "E/f"])

    def test_llm_defaults_and_types(self):
        cfg = rc.load(os.path.join(self.tmp.name, "nope.env"))
        self.assertEqual(cfg["REVIEW_LLM_REPOS"], ["WeyeTech/AudioVerse"])
        self.assertEqual(cfg["REVIEW_LLM_KEY_FILE"], "")
        self.assertEqual(cfg["REVIEW_LLM_UPSTREAM"], "https://litellm.staging-we.com")
        self.assertEqual((cfg["REVIEW_LLM_MAX_REQUESTS"], cfg["REVIEW_LLM_MAX_TOKENS"]), (400, 3000000))
        cfg = self.write("REVIEW_LLM_REPOS=A/b , C/d\nREVIEW_LLM_MAX_REQUESTS=9\nREVIEW_LLM_MAX_TOKENS=x\n")
        self.assertEqual(cfg["REVIEW_LLM_REPOS"], ["A/b", "C/d"])
        self.assertEqual(cfg["REVIEW_LLM_MAX_REQUESTS"], 9)
        self.assertEqual(cfg["REVIEW_LLM_MAX_TOKENS"], 3000000)   # a bad number keeps the default

    def test_partial_file_keeps_other_defaults(self):
        cfg = self.write("REVIEW_OWNER=someone\n")
        self.assertEqual(cfg["REVIEW_OWNER"], "someone")
        self.assertEqual(cfg["REVIEW_DEBOUNCE_SECONDS"], 600)

    def test_shipped_file_matches_defaults(self):
        shipped = rc.load(SHIPPED)
        self.assertEqual(shipped, rc.load(os.path.join(self.tmp.name, "nope.env")))
        self.assertEqual(shipped["REVIEW_STATE_DIR"], "/var/lib/claude-review")
        self.assertEqual(shipped["REVIEW_APPROVE_WINDOW_SECONDS"], 259200)
        self.assertEqual(shipped["REVIEW_PAUSE_RETRY_SECONDS"], 1800)


if __name__ == "__main__":
    unittest.main()
