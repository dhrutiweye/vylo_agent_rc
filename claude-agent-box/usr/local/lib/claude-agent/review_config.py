"""Settings for the PR review runner, read from /etc/claude-code/review-runner.env (KEY=VALUE lines).

load() returns a dict with every key present: the file's value, converted, else the default below. The runner and
the chat bridge both import this module; the bridge never imports the runner. Stdlib only.
"""
CONF_FILE = "/etc/claude-code/review-runner.env"

DEFAULTS = {
    "REVIEW_OWNER": "dhrutiman",
    "REVIEW_OWNER_NAME": "Dhrutiman",
    "REVIEW_GH_LOGIN": "dhrutiweye",
    "REVIEW_USER": "dhrutiman-review",
    "REVIEW_REPOS": "WeyeTech/voiceLog",
    "REVIEW_STACK_REPOS": "WeyeTech/voiceLog",   # only these repos' PRs run on the test stack
    "REVIEW_LLM_REPOS": "WeyeTech/AudioVerse",   # repos whose runs get the model proxy and the live-chat env
    "REVIEW_LLM_KEY_FILE": "",                    # empty = <REVIEW_STATE_DIR>/<REVIEW_OWNER>/staging-litellm-key
    "REVIEW_LLM_UPSTREAM": "https://litellm.staging-we.com",
    "REVIEW_LLM_MAX_REQUESTS": "400",
    "REVIEW_LLM_MAX_TOKENS": "3000000",
    "REVIEW_STATE_DIR": "/var/lib/claude-review",
    "REVIEW_POLL_SECONDS": "1800",
    "REVIEW_DEBOUNCE_SECONDS": "600",
    "REVIEW_RUN_TIMEOUT_SECONDS": "3600",
    "REVIEW_MAX_TURNS": "200",
    "REVIEW_MODEL": "opus",
    "REVIEW_EFFORT": "high",
    "REVIEW_MEMORY_MAX": "2G",
    "REVIEW_CI_WAIT_SECONDS": "1800",
    "REVIEW_APPROVE_WINDOW_SECONDS": "259200",
    "REVIEW_PAUSE_RETRY_SECONDS": "1800",
    "REVIEW_DRY_RUN": "1",
    "REVIEW_STACK": "0",
    "REVIEW_MIN_MEM_GB": "6",
    "REVIEW_MIN_DISK_GB": "10",
}


def _convert(key, value):
    if key.endswith("_SECONDS") or key == "REVIEW_MAX_TURNS" or key.startswith("REVIEW_MIN_") \
            or key in ("REVIEW_LLM_MAX_REQUESTS", "REVIEW_LLM_MAX_TOKENS"):
        return int(value)
    if key in ("REVIEW_DRY_RUN", "REVIEW_STACK"):
        return value.strip().lower() in ("1", "true", "yes")
    if key in ("REVIEW_REPOS", "REVIEW_STACK_REPOS", "REVIEW_LLM_REPOS"):
        return [r.strip() for r in value.split(",") if r.strip()]
    return value


def load(path=CONF_FILE):
    raw = dict(DEFAULTS)
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    raw[k.strip()] = v.strip()
    except OSError:
        pass
    cfg = {}
    for k, v in raw.items():
        try:
            cfg[k] = _convert(k, v)
        except ValueError:  # a bad number in the file: keep the default rather than stop the service
            cfg[k] = _convert(k, DEFAULTS[k]) if k in DEFAULTS else v
    return cfg
