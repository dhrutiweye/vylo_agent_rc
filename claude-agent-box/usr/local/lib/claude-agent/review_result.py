"""Reading what the review session wrote, and the text built from it.

The session is untrusted. It writes <run_dir>/out/result.json (owned by the review user); the root runner reads it
here with the box's no-symlink, owner-checked readers, validates it by hand against result.schema.json (same shape,
documented for the session in UNATTENDED.md) and only then builds the GitHub review body and the Chat message from
it. A refused file raises BadResult with a short reason that never contains the file's content.

  load(run_dir, uid, expected_sha) -> dict      raises BadResult
  review_body(result)              -> str       the GitHub review text, at most 60000 characters
  chat_text(entry, pr, result, dry_run) -> str  the message for Dhrutiman, at most 3000 characters

Standard library only.
"""
from __future__ import annotations

import json
import os

import agent_outbox

MAX_RESULT_BYTES = 262144
MAX_REVIEW_BODY = 60000
MAX_CHAT = 3000
MAX_TITLE = 120
CUT_NOTE = "… (truncated, full report on the box)"

REQUIRED_KEYS = ("sha", "verdict", "ran_on_stack", "not_run_reason", "blockers", "decisions", "suggestions",
                 "contract", "review_body", "report_path")


class BadResult(Exception):
    """result.json is missing, unsafe or does not match the schema. The message is a short reason only."""


def load(run_dir, uid, expected_sha):
    """The validated result dict from <run_dir>/out/result.json, written by `uid` for the commit `expected_sha`."""
    try:
        dfd = agent_outbox.open_user_dir(os.path.join(run_dir, "out"), "", uid)
    except OSError:
        raise BadResult("out folder missing or not the review user's")
    try:
        raw = agent_outbox.read_user_file(dfd, "result.json", uid, max_bytes=MAX_RESULT_BYTES)
    finally:
        os.close(dfd)
    if raw is None:
        raise BadResult("result.json missing, unsafe or over %d bytes" % MAX_RESULT_BYTES)
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        raise BadResult("result.json is not valid JSON")
    _validate(data, expected_sha)
    return data


def _is_str(v):
    return isinstance(v, str)


def _items(v, name, keys):
    if not isinstance(v, list):
        raise BadResult("%s must be a list" % name)
    for it in v:
        if not isinstance(it, dict) or set(it) != set(keys) or not all(_is_str(it[k]) for k in keys):
            raise BadResult("%s entries must be {%s}" % (name, ", ".join(keys)))
        if len(it["title"]) > MAX_TITLE:
            raise BadResult("%s title is over %d characters" % (name, MAX_TITLE))


def _str_list(v, name):
    if not isinstance(v, list) or not all(_is_str(s) for s in v):
        raise BadResult("%s must be a list of strings" % name)


def _validate(r, expected_sha):
    if not isinstance(r, dict):
        raise BadResult("result is not an object")
    if set(r) - set(REQUIRED_KEYS):
        raise BadResult("unexpected top-level key")
    missing = [k for k in REQUIRED_KEYS if k not in r]
    if missing:
        raise BadResult("missing key: %s" % missing[0])
    if not _is_str(r["sha"]):
        raise BadResult("sha must be a string")
    if r["verdict"] not in ("clean", "blocked"):
        raise BadResult("verdict must be clean or blocked")
    if not isinstance(r["ran_on_stack"], bool):
        raise BadResult("ran_on_stack must be true or false")
    reason = r["not_run_reason"]
    if reason is not None and not _is_str(reason):
        raise BadResult("not_run_reason must be a string or null")
    if not r["ran_on_stack"] and not (reason or "").strip():
        raise BadResult("not_run_reason is required when ran_on_stack is false")
    _items(r["blockers"], "blockers", ("title", "detail"))
    _items(r["decisions"], "decisions", ("title", "question"))
    _str_list(r["suggestions"], "suggestions")
    c = r["contract"]
    if not isinstance(c, dict) or set(c) != {"breaking", "additive", "frontend_owner"}:
        raise BadResult("contract must be {breaking, additive, frontend_owner}")
    _str_list(c["breaking"], "contract.breaking")
    _str_list(c["additive"], "contract.additive")
    if c["frontend_owner"] is not None and not _is_str(c["frontend_owner"]):
        raise BadResult("contract.frontend_owner must be a string or null")
    if not _is_str(r["review_body"]) or not r["review_body"].strip():
        raise BadResult("review_body must be a non-empty string")
    if not _is_str(r["report_path"]):
        raise BadResult("report_path must be a string")
    if (r["verdict"] == "blocked") != bool(r["blockers"]):
        raise BadResult("verdict must be blocked exactly when there are blockers")
    if r["sha"] != expected_sha:
        raise BadResult("wrong sha")


def review_body(result):
    """The GitHub review text, cut to 60000 characters (cut text ends with a note)."""
    body = result["review_body"]
    if len(body) <= MAX_REVIEW_BODY:
        return body
    return body[:MAX_REVIEW_BODY - len(CUT_NOTE)] + CUT_NOTE


def _one_line(s):
    return " ".join(str(s).split())


def chat_text(entry, pr, result, dry_run, own=False):
    """The Chat message for Dhrutiman. Over 3000 characters it keeps the first sentence and the reply sentence and
    shrinks the decisions (clean) or blockers (blocked): to titles, then to as many titles as fit plus '+k more'."""
    n = entry.pr
    sha7 = entry.sha[:7]
    blocked = result["verdict"] == "blocked"
    if blocked:
        items = [(_one_line(b["title"]), _one_line(b["detail"])) for b in result["blockers"]]
        tail = ' If a blocker is wrong, reply "approve %d".' % n
        post = "REQUEST_CHANGES"
        if own:
            tail, post = " It is your own PR, so it went up as a comment and there is nothing to approve.", "COMMENT"
    else:
        items = [(_one_line(d["title"]), _one_line(d["question"])) for d in result["decisions"]]
        tail = ' Approving merges it. Reply "approve %d".' % n
        post = "COMMENT"
        if own:
            tail = " It is your own PR, so there is nothing to approve."
        reason = ("run on stack" if result["ran_on_stack"]
                  else "NOT run: %s" % _one_line(result["not_run_reason"])[:200])
        title = _one_line(pr.get("title", ""))[:200]
        head = "#%d %s by %s — clean at %s (%s)." % (n, title, _one_line(pr.get("author", ""))[:200], sha7, reason)
    prefix = "[dry run] " if dry_run else ""
    suffix = " Would post: %s." % post if dry_run else ""

    def build(listing):
        if blocked:
            what = "blockers posted as a comment" if own else "request changes posted"
            return "%s#%d — %s at %s: %s.%s%s" % (prefix, n, what, sha7, listing, tail, suffix)
        mid = " Decisions: %s." % listing if listing else ""
        return "%s%s%s%s%s" % (prefix, head, mid, tail, suffix)

    def full(with_text):
        return " ".join("%d) %s%s" % (i, t, " — " + x if with_text and x else "") for i, (t, x) in enumerate(items, 1))

    for listing in (full(True), full(False)):
        text = build(listing)
        if len(text) <= MAX_CHAT:
            return text
    for shown in range(len(items) - 1, -1, -1):
        titles = [" ".join(["%d) %s" % (i, t) for i, (t, _) in enumerate(items[:shown], 1)])] if shown else []
        listing = " ".join(titles + ["+%d more" % (len(items) - shown)])
        text = build(listing)
        if len(text) <= MAX_CHAT:
            return text
    return text[:MAX_CHAT]
