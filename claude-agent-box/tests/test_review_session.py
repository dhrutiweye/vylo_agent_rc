"""Tests for review_session.py (launch_argv, classify) and the review-exec script. No claude, no systemd.

  python3 -m unittest tests.test_review_session -v      (from the bundle directory)
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from unittest import mock

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "usr", "local", "lib", "claude-agent"))
import review_session as rs  # noqa: E402

SHA = "abcdef1234567890abcdef1234567890abcdef12"
LIMITS = {"REVIEW_USER": "dhrutiman-review", "REVIEW_OWNER": "dhrutiman", "REVIEW_STATE_DIR": "/var/lib/claude-review", "REVIEW_MEMORY_MAX": "2G", "REVIEW_RUN_TIMEOUT_SECONDS": 900, "REVIEW_MAX_TURNS": 40, "REVIEW_MODEL": "opus", "REVIEW_EFFORT": "high"}


class Entry:
    repo, pr, sha = "WeyeTech/voiceLog", 749, SHA


def result(text, status=None, is_error=True):
    return json.dumps({"type": "result", "subtype": "success", "is_error": is_error, "result": text,
                       "terminal_reason": "api_error", "api_error_status": status})


class TestClassify(unittest.TestCase):
    def test_signed_out_json_is_signin(self):
        out = '{"type":"result","subtype":"success","is_error":true,"result":"Not logged in · Please run /login","terminal_reason":"api_error","api_error_status":null}'
        self.assertEqual(rs.classify(0, out), "signin")

    def test_session_limit_is_usage(self):
        for text in ("You've hit your session limit", "Request rejected (429)", "Server is temporarily limiting requests"):
            self.assertEqual(rs.classify(1, result(text)), "usage", text)

    def test_token_revoked_or_expired_is_signin(self):
        for text in ("OAuth token revoked", "Login expired"):
            self.assertEqual(rs.classify(1, result(text)), "signin", text)
        observed = '{"type":"result","subtype":"success","is_error":true,"result":"Failed to authenticate. API Error: 401 OAuth access token is invalid.","terminal_reason":"api_error","api_error_status":401}'
        self.assertEqual(rs.classify(1, observed), "signin")

    def test_status_codes(self):
        self.assertEqual(rs.classify(1, result("x", 403)), "signin")
        self.assertEqual(rs.classify(1, result("x", 429)), "usage")

    def test_rc_124_is_timeout(self):
        self.assertEqual(rs.classify(124, ""), "timeout")
        self.assertEqual(rs.classify(124, result("Not logged in")), "timeout")

    def test_is_error_other_is_failed(self):
        self.assertEqual(rs.classify(1, result("boom")), "failed")

    def test_unparsable_is_failed(self):
        self.assertEqual(rs.classify(0, "garbage"), "failed")
        self.assertEqual(rs.classify(0, ""), "failed")
        self.assertEqual(rs.classify(0, "[1]"), "failed")

    def test_ok(self):
        self.assertEqual(rs.classify(0, result("done", is_error=False)), "ok")

    def test_last_json_line_wins(self):
        self.assertEqual(rs.classify(0, "noise\n" + result("done", is_error=False) + "\n"), "ok")


class TestLaunchArgv(unittest.TestCase):
    def test_launch_argv_runs_as_review_user_with_env(self):
        with mock.patch.object(rs.time, "time", return_value=1700000000.9):
            argv = rs.launch_argv("/srv/runs/x-749-abcdef1", Entry, LIMITS)
        self.assertEqual(argv[0], "systemd-run")
        for flag in ("--wait", "--collect", "--pipe"):
            self.assertIn(flag, argv)
        self.assertEqual(argv[argv.index("--unit") + 1], "claude-review-dhrutiman-review.749.1700000000")
        self.assertEqual(argv[argv.index("--uid") + 1], "dhrutiman-review")
        self.assertEqual(argv[argv.index("--gid") + 1], "dhrutiman-review")
        self.assertEqual(argv[argv.index("--slice") + 1], "claudeagents.slice")
        self.assertEqual(argv[argv.index("--working-directory") + 1], "/srv/runs/x-749-abcdef1/in/src")
        props = [argv[i + 1] for i, a in enumerate(argv) if a == "-p"]
        self.assertEqual(props, ["MemoryMax=2G", "RuntimeMaxSec=960", "Nice=10", "IOWeight=50",
                                 "LoadCredential=review-token:/var/lib/claude-review/dhrutiman/review-token"])
        env = [argv[i + 1] for i, a in enumerate(argv) if a == "--setenv"]
        self.assertEqual(env, [
            "HOME=/home/dhrutiman-review", "USER=dhrutiman-review", "TERM=dumb",
            "PATH=/home/dhrutiman-review/.local/bin:/usr/local/bin:/usr/bin:/bin",
            "CLAUDE_AGENT_REVIEW=WeyeTech/voiceLog#749@" + SHA, "REVIEW_RUN_DIR=/srv/runs/x-749-abcdef1",
            "REVIEW_MAX_TURNS=40", "REVIEW_TIMEOUT_SECONDS=900", "REVIEW_MODEL=opus", "REVIEW_EFFORT=high"])
        self.assertEqual(argv[-1], "/usr/local/bin/review-exec")
        self.assertFalse([a for a in argv if "review-token" in a and not a.startswith("LoadCredential=review-token:")])

    def _env(self, limits):
        argv = rs.launch_argv("/srv/runs/x-749-abcdef1", Entry, limits)
        return [argv[i + 1] for i, a in enumerate(argv) if a == "--setenv"]

    def test_stack_on_sets_project_and_work_dir(self):
        env = self._env(dict(LIMITS, REVIEW_STACK=True))
        self.assertIn("PR_STACK_PROJECT=prreview", env)
        self.assertIn("PR_REVIEW_WORK=/home/dhrutiman-review/.cache/prreview", env)

    def test_stack_on_for_a_repo_without_a_stack_reads_only_and_says_why(self):
        class AV:
            repo, pr, sha = "WeyeTech/AudioVerse", 333, SHA
        for limits in (dict(LIMITS, REVIEW_STACK=True),
                       dict(LIMITS, REVIEW_STACK=True, REVIEW_STACK_REPOS=["WeyeTech/voiceLog"])):
            argv = rs.launch_argv("/srv/runs/x-333-abcdef1", AV, limits)
            env = [argv[i + 1] for i, a in enumerate(argv) if a == "--setenv"]
            self.assertFalse([e for e in env if e.startswith(("PR_STACK_PROJECT", "PR_REVIEW_WORK"))])
            self.assertIn("PR_STACK_OFF_REASON=no test stack for WeyeTech/AudioVerse", env)

    def test_stack_off_sets_no_reason_either(self):
        self.assertFalse([e for e in self._env(LIMITS) if e.startswith("PR_STACK_OFF_REASON")])

    def test_llm_repo_on_the_stack_gets_proxy_env_and_no_key(self):
        class AV:
            repo, pr, sha = "WeyeTech/AudioVerse", 333, SHA
        limits = dict(LIMITS, REVIEW_STACK=True, REVIEW_STACK_REPOS=["WeyeTech/voiceLog", "WeyeTech/AudioVerse"],
                      REVIEW_LLM_REPOS=["WeyeTech/AudioVerse"], REVIEW_LLM_KEY_FILE="/root/secret-key-file")
        argv = rs.launch_argv("/srv/runs/x-333-abcdef1", AV, limits)
        env = [argv[i + 1] for i, a in enumerate(argv) if a == "--setenv"]
        self.assertIn("PR_STACK_PROJECT=prreview", env)
        self.assertIn("AV_LLM_BASE_URL=http://prreview-llm-proxy:4000", env)
        self.assertIn("AV_LLM_USAGE_LOG=/srv/runs/x-333-abcdef1/llm/usage.jsonl", env)
        self.assertIn("VL_MASTER_DIR=/srv/runs/x-333-abcdef1/in/voicelog-master", env)
        self.assertNotIn("secret-key-file", " ".join(argv))
        self.assertFalse([e for e in env if "KEY" in e.upper().split("=")[0]])

    def test_llm_off_reason_replaces_the_proxy_env(self):
        class AV:
            repo, pr, sha = "WeyeTech/AudioVerse", 333, SHA
        limits = dict(LIMITS, REVIEW_STACK=True, REVIEW_STACK_REPOS=["WeyeTech/voiceLog", "WeyeTech/AudioVerse"],
                      REVIEW_LLM_REPOS=["WeyeTech/AudioVerse"])
        argv = rs.launch_argv("/srv/runs/x-333-abcdef1", AV, limits, llm_off="the model proxy did not start")
        env = [argv[i + 1] for i, a in enumerate(argv) if a == "--setenv"]
        self.assertIn("PR_STACK_PROJECT=prreview", env)
        self.assertIn("AV_LLM_OFF_REASON=the model proxy did not start", env)
        self.assertFalse([e for e in env if e.startswith(("AV_LLM_BASE_URL", "AV_LLM_USAGE_LOG", "VL_MASTER_DIR"))])

    def test_stack_repo_outside_llm_repos_gets_none_of_it(self):
        limits = dict(LIMITS, REVIEW_STACK=True, REVIEW_LLM_REPOS=["WeyeTech/AudioVerse"])
        env = self._env(limits)   # voiceLog
        self.assertFalse([e for e in env if e.startswith(("AV_LLM", "VL_MASTER_DIR"))])

    def test_llm_repos_parses_list_or_string_and_defaults(self):
        self.assertEqual(rs.llm_repos({}), ["WeyeTech/AudioVerse"])
        self.assertEqual(rs.llm_repos({"REVIEW_LLM_REPOS": "A/b"}), ["A/b"])
        self.assertEqual(rs.llm_repos({"REVIEW_LLM_REPOS": ["A/b", "C/d"]}), ["A/b", "C/d"])

    def test_stack_off_sets_neither(self):
        for limits in (LIMITS, dict(LIMITS, REVIEW_STACK=False)):
            env = self._env(limits)
            self.assertFalse([e for e in env if e.startswith(("PR_STACK_PROJECT", "PR_REVIEW_WORK"))])


def load_exec():
    path = os.path.join(HERE, "..", "usr", "local", "bin", "review-exec")
    loader = SourceFileLoader("review_exec", path)
    mod = module_from_spec(spec_from_loader("review_exec", loader))
    loader.exec_module(mod)
    return mod


class TestReviewExec(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.home = os.path.join(self.tmp.name, "home"); self.run_dir = os.path.join(self.tmp.name, "run")
        os.makedirs(os.path.join(self.home, ".claude")); os.makedirs(os.path.join(self.run_dir, "in", "src"))
        self.unattended = os.path.join(self.tmp.name, "UNATTENDED.md")
        with open(self.unattended, "w") as f:
            f.write("BE CAREFUL")
        self.env = {"HOME": self.home, "REVIEW_RUN_DIR": self.run_dir, "REVIEW_MAX_TURNS": "40", "REVIEW_TIMEOUT_SECONDS": "900", "REVIEW_MODEL": "opus", "REVIEW_EFFORT": "high",
                    "CLAUDE_AGENT_REVIEW": "WeyeTech/voiceLog#749@" + SHA, "PATH": "/usr/bin"}
        self.creds = os.path.join(self.tmp.name, "creds"); os.makedirs(self.creds)
        self.env["CREDENTIALS_DIRECTORY"] = self.creds
        self.mod = load_exec()
        self.mod.UNATTENDED = self.unattended

    def token(self, text):
        with open(os.path.join(self.creds, "review-token"), "w") as f:
            f.write(text)

    def go(self):
        out = []
        with mock.patch.dict(os.environ, self.env, clear=True), mock.patch("builtins.print", lambda *a, **k: out.append(" ".join(map(str, a)))):
            rc = self.mod.main()
        return rc, "\n".join(out)

    def test_token_in_env_not_argv(self):
        self.token("  sk-secret\n")
        with mock.patch.object(self.mod.subprocess, "run", return_value=subprocess.CompletedProcess([], 3, stdout='{"x":1}\n', stderr="")) as run:
            rc, out = self.go()
        self.assertEqual((rc, out), (3, '{"x":1}'))
        cmd, kw = run.call_args[0][0], run.call_args[1]
        self.assertNotIn("sk-secret", " ".join(cmd))
        self.assertEqual(kw["env"]["CLAUDE_CODE_OAUTH_TOKEN"], "sk-secret")
        self.assertEqual(kw["cwd"], os.path.join(self.run_dir, "in", "src"))
        self.assertEqual(kw["timeout"], 870)
        self.assertEqual(cmd[0:2], ["claude", "-p"])
        self.assertEqual(cmd[2], "Review PR WeyeTech/voiceLog#749 at %s per the unattended mode. Inputs in %s/in, write %s/out/result.json"
                         % (SHA, self.run_dir, self.run_dir))
        self.assertEqual(cmd[cmd.index("--max-turns") + 1], "40")
        self.assertEqual(cmd[cmd.index("--output-format") + 1], "json")
        self.assertEqual(cmd[cmd.index("--append-system-prompt") + 1], "BE CAREFUL")
        self.assertEqual(cmd[cmd.index("--model") + 1], "opus")
        self.assertNotIn("--setting-sources", cmd)   # it would drop the box's managed settings (guard, audit)
        self.assertIn("--strict-mcp-config", cmd)
        self.assertEqual(cmd[cmd.index("--effort") + 1], "high")

    def test_missing_token_is_signin_shaped(self):
        with mock.patch.object(self.mod.subprocess, "run") as run:
            rc, out = self.go()
        run.assert_not_called()
        self.assertEqual(rc, 0)
        self.assertEqual(rs.classify(rc, out), "signin")
        self.token("   \n")
        rc, out = self.go()
        self.assertEqual(rs.classify(rc, out), "signin")

    def test_token_is_not_read_from_the_home(self):
        with open(os.path.join(self.home, ".claude", "review-token"), "w") as f:
            f.write("planted")
        with mock.patch.object(self.mod.subprocess, "run") as run:
            rc, out = self.go()
        run.assert_not_called()
        self.assertEqual(rs.classify(rc, out), "signin")

    def test_missing_unattended_file_is_failed(self):
        self.token("t"); os.remove(self.unattended)
        with mock.patch.object(self.mod.subprocess, "run") as run:
            rc, out = self.go()
        run.assert_not_called()
        self.assertEqual((rc, rs.classify(rc, out)), (0, "failed"))
        self.assertIn("unattended mode file missing", out)

    def test_timeout_is_124(self):
        self.token("t")
        with mock.patch.object(self.mod.subprocess, "run", side_effect=subprocess.TimeoutExpired("claude", 870)):
            rc, _ = self.go()
        self.assertEqual(rc, 124)


if __name__ == "__main__":
    unittest.main()
