"""The headless review session, seen from the runner (root): how it is started and how its outcome is read.

launch_argv() builds the systemd-run command line that runs /usr/local/bin/review-exec as the review user in its own
capped unit (same shape as claude-agent-jobs). classify() turns the exit code and Claude's JSON on stdout into
"ok" | "signin" | "usage" | "failed" | "timeout". Stdlib only.
"""
import json
import time

UNIT_PREFIX = "claude-review-"
SIGNIN_TEXT = ("not logged in", "login expired", "oauth token revoked", "failed to authenticate", "invalid api key",
               "oauth access token is invalid")
USAGE_TEXT = ("session limit", "usage limit", "hit your", "request rejected (429)", "temporarily limiting", "rate limit")


def stack_repos(limits):
    """The repos whose PRs run on the test stack (REVIEW_STACK_REPOS), voiceLog when unset."""
    repos = limits.get("REVIEW_STACK_REPOS", ["WeyeTech/voiceLog"])
    return [repos] if isinstance(repos, str) else list(repos)


def llm_repos(limits):
    """The repos whose runs get the model proxy and the live-chat env (REVIEW_LLM_REPOS), AudioVerse when unset."""
    repos = limits.get("REVIEW_LLM_REPOS", ["WeyeTech/AudioVerse"])
    return [repos] if isinstance(repos, str) else list(repos)


def uses_llm(entry, limits):
    """True when this run is on the stack AND its repo may use the model proxy."""
    return bool(limits.get("REVIEW_STACK")) and entry.repo in stack_repos(limits) and entry.repo in llm_repos(limits)


def launch_argv(run_dir, entry, limits, llm_off=None):
    """`limits` is the runner config (REVIEW_USER, REVIEW_OWNER, REVIEW_STATE_DIR, REVIEW_MEMORY_MAX, REVIEW_RUN_TIMEOUT_SECONDS, REVIEW_MAX_TURNS).
    The token is root-only at <REVIEW_STATE_DIR>/<owner>/review-token and reaches review-exec as a systemd credential
    (LoadCredential), never through the review user's home or any argv.
    --pipe forwards the unit's stdio, so Claude's JSON reaches the runner's stdout.
    llm_off: why there is no model for this run (the proxy did not start). The session then gets AV_LLM_OFF_REASON
    instead of the proxy's address, skips Level 2 and says why in its report."""
    user = limits["REVIEW_USER"]
    home = "/home/" + user
    timeout = int(limits["REVIEW_RUN_TIMEOUT_SECONDS"])
    unit = "%s%s.%d.%d" % (UNIT_PREFIX, user, entry.pr, int(time.time()))
    env = ["HOME=" + home, "USER=" + user, "TERM=dumb", "PATH=%s/.local/bin:/usr/local/bin:/usr/bin:/bin" % home,
           "CLAUDE_AGENT_REVIEW=%s#%d@%s" % (entry.repo, entry.pr, entry.sha), "REVIEW_RUN_DIR=" + run_dir,
           "REVIEW_MAX_TURNS=%d" % int(limits["REVIEW_MAX_TURNS"]), "REVIEW_TIMEOUT_SECONDS=%d" % timeout,
           "REVIEW_MODEL=" + str(limits.get("REVIEW_MODEL", "opus")), "REVIEW_EFFORT=" + str(limits.get("REVIEW_EFFORT", "high"))]
    cmd = ["systemd-run", "--wait", "--collect", "--quiet", "--pipe", "--unit", unit, "--uid", user, "--gid", user,
           "--slice", "claudeagents.slice", "--working-directory", run_dir + "/in/src",
           "-p", "MemoryMax=" + str(limits["REVIEW_MEMORY_MAX"]), "-p", "RuntimeMaxSec=%d" % (timeout + 60),
           "-p", "Nice=10", "-p", "IOWeight=50",
           "-p", "LoadCredential=review-token:%s/%s/review-token" % (limits["REVIEW_STATE_DIR"], limits["REVIEW_OWNER"])]
    if limits.get("REVIEW_STACK"):
        if entry.repo in stack_repos(limits):
            env += ["PR_STACK_PROJECT=prreview", "PR_REVIEW_WORK=%s/.cache/prreview" % home]
            if entry.repo in llm_repos(limits) and llm_off:   # no model: Level 2 is skipped, and the report says why
                env += ["AV_LLM_OFF_REASON=" + llm_off]
            elif entry.repo in llm_repos(limits):   # the proxy holds the key; the session only learns where it is
                env += ["AV_LLM_BASE_URL=http://prreview-llm-proxy:4000",
                        "AV_LLM_USAGE_LOG=%s/llm/usage.jsonl" % run_dir,
                        "VL_MASTER_DIR=%s/in/voicelog-master" % run_dir]
        else:   # the test stack builds voiceLog only: this PR is reviewed by reading, and says why
            env += ["PR_STACK_OFF_REASON=no test stack for %s" % entry.repo]
    for e in env:
        cmd += ["--setenv", e]
    return cmd + ["/usr/local/bin/review-exec"]


def _parse(stdout):
    """The result object: the last line of stdout that is a JSON object, else None."""
    for line in reversed((stdout or "").strip().splitlines()):
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def classify(rc, stdout):
    if rc == 124:
        return "timeout"
    obj = _parse(stdout)
    if obj is None:
        return "failed"
    if not obj.get("is_error"):
        return "ok"
    status, text = obj.get("api_error_status"), str(obj.get("result") or "").lower()
    if status in (401, 403) or any(s in text for s in SIGNIN_TEXT):
        return "signin"
    if status == 429 or any(s in text for s in USAGE_TEXT):
        return "usage"
    return "failed"
