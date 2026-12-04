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


MAX_BULLETS = 5      # the Chat message lists at most this many titles, then "+k more"
MAX_BULLET = 100     # one bullet's characters in the Chat note (not MAX_TITLE: a second MAX_TITLE replaced the check's 120)
MAX_HEAD = 90        # the PR title's characters in the first line


def _cut(s, n):
    s = _one_line(s)
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


BR = "  \n"   # a Markdown hard line break: Chat reads the bot's text as Markdown, where a bare "\n" shows as a space


def chat_text(entry, pr, result, dry_run, own=False, link=None, report=None):
    """The Chat message for Dhrutiman, written as Markdown (Chat's default for the bot's text):
        **#<n> <title>** (by <author>)
        <Changes requested | Clean | ...> at <sha7> · <ran on the stack | not run: why>
        **Blockers:** | **Decisions for you:**
        1. <title>                       (at most MAX_BULLETS, then one more item "+k more")

        Report: ~/<report>               (when the report was copied to the owner's home)
        <the reply line>
        [Full review](<link>)            (only when there is a posted review to link to)
    Lines in a block end in a hard break (two spaces); a blank line separates the blocks. Only titles go in it; the
    detail is behind the link. Always under MAX_CHAT."""
    n = entry.pr
    sha7 = entry.sha[:7]
    blocked = result["verdict"] == "blocked"
    if blocked:
        items, label = [b["title"] for b in result["blockers"]], "Blockers:"
        verdict = "Blockers posted as a comment" if own else "Changes requested"
        reply = ("It is your own PR, so there is nothing to approve" if own
                 else 'If a blocker is wrong, reply "approve %d"' % n)
        post = "COMMENT" if own else "REQUEST_CHANGES"
    else:
        items, label = [d["title"] for d in result["decisions"]], "Decisions for you:"
        verdict = "Clean"
        reply = ("It is your own PR, so there is nothing to approve" if own
                 else 'Approving merges it. Reply "approve %d"' % n)
        post = "COMMENT"
    ran = "ran on the stack" if result["ran_on_stack"] else "not run: %s" % (_cut(result["not_run_reason"], 80))
    head = ["%s**#%d %s** (by %s)" % ("[dry run] " if dry_run else "", n, (_cut(pr.get("title", ""), MAX_HEAD)),
                                     (_cut(pr.get("author", ""), 40))),
            "%s at %s · %s" % (verdict, sha7, ran)]
    top = BR.join(head)
    if items:
        shown = items[:MAX_BULLETS]
        listing = ["%d. %s" % (i, (_cut(t, MAX_BULLET))) for i, t in enumerate(shown, 1)]
        if len(items) > len(shown):
            listing.append("%d. +%d more" % (len(shown) + 1, len(items) - len(shown)))
        top += BR + "**%s**\n" % label + "\n".join(listing)
    tail = (["Report: ~/" + (_cut(report, 200))] if report else []) + [reply]
    if dry_run:
        tail.append("Would post: %s" % post)
    elif link:
        tail.append("[Full review](%s)" % link)
    return (top + "\n\n" + BR.join(tail))[:MAX_CHAT]
