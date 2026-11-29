"""Approvals for the PR review runner: the owner's chat reply becomes a GitHub approval. Stdlib only.

An approval merges a PR, so only this code does it, never a model, and only for what was offered: the exact head
SHA the review named, within the window, on a PR that is still open and still at that head (re-read from GitHub
immediately before posting). Anything else drops the offer and, when the head moved, queues a new review.

State is one JSON file keyed "<repo>#<pr>" -> {sha, blockers, offered_at, confirm_pending}, rewritten on every
change (temp file + os.replace, mode 600).
"""
import json
import os
import re
import time

from review_github import GitHubError
from review_queue import Entry

COMMAND = re.compile(r"^(approve|yes)\s+(?:([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#)?(\d+)$", re.IGNORECASE | re.ASCII)
CONFIRM = '#%d has %d blocker(s): %s — approve anyway? Reply "yes %d".'


class Offers:
    def __init__(self, path, now=time.time, dry_run=False, window_s=259200, repos=(), approver="Dhrutiman",
                 owner_login=None):
        self.path, self.now, self.dry_run = path, now, dry_run
        self.window_s, self.repos, self.approver = window_s, tuple(repos), approver
        self.owner_login = (owner_login or "").lower()   # GitHub refuses an approval of your own PR

    # ------------------------------------------------------------------ storage
    def _load(self):
        try:
            with open(self.path) as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, offers):
        directory = os.path.dirname(self.path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(offers, f, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    def _drop(self, key):
        offers = self._load()
        if offers.pop(key, None) is not None:
            self._save(offers)

    # ------------------------------------------------------------------ offers
    def offer(self, repo, pr, sha, blockers):
        """Record what the owner was offered; replaces any earlier offer for the PR (confirmation starts over)."""
        offers = self._load()
        offers["%s#%d" % (repo, pr)] = {"sha": sha, "blockers": list(blockers), "offered_at": self.now(),
                                        "confirm_pending": False}
        self._save(offers)

    @staticmethod
    def _valid(offer):
        return (isinstance(offer, dict) and isinstance(offer.get("sha"), str) and bool(offer["sha"])
                and isinstance(offer.get("offered_at"), (int, float)) and not isinstance(offer["offered_at"], bool)
                and isinstance(offer.get("blockers"), list))

    # ------------------------------------------------------------------ commands
    def handle(self, command, gh, queue):
        m = COMMAND.match((command or "").strip())
        if not m:
            return "Not a command I know."
        verb, repo, n = m.group(1).lower(), m.group(2), int(m.group(3))
        if repo is not None:
            if repo not in self.repos:
                return "I don't review %s." % repo
        else:
            offers = self._load()
            found = [r for r in self.repos if self._valid(offers.get("%s#%d" % (r, n)))]
            if not found:
                return "Nothing waiting for #%d." % n
            if len(found) > 1:
                return 'Which one? Reply "approve <repo>#<N>".'
            repo = found[0]
        key = "%s#%d" % (repo, n)
        offer = self._load().get(key)
        if not self._valid(offer):  # missing or malformed (no sha, offered_at or blockers): no offer
            return "Nothing waiting for #%d." % n
        if verb == "yes" and not offer.get("confirm_pending"):
            return "Nothing waiting for #%d." % n

        try:
            live = gh.pr(repo, n)
        except GitHubError:
            return "Could not approve #%d: GitHub error, try again." % n
        if live["state"] != "open" or live["merged"]:
            self._drop(key)
            return "#%d is %s; nothing to approve." % (n, "merged" if live["merged"] else "closed")
        if self.owner_login and str(live.get("author", "")).lower() == self.owner_login:
            self._drop(key)
            return "#%d is your own PR; nothing to approve." % n
        if live["head_sha"] != offer["sha"]:
            self._drop(key)
            self._requeue(queue, repo, n, live)
            return "#%d moved to %s, re-reviewing." % (n, live["head_sha"][:7])
        if self.now() - offer["offered_at"] > self.window_s:
            self._drop(key)
            self._requeue(queue, repo, n, live, force=True)
            return "The review of #%d is older than %d hours; re-reviewing it." % (n, self.window_s // 3600)

        if offer["blockers"] and not offer.get("confirm_pending"):
            offers = self._load()
            offers[key]["confirm_pending"] = True
            self._save(offers)
            return CONFIRM % (n, len(offer["blockers"]), "; ".join(offer["blockers"]), n)
        if offer["blockers"] and verb != "yes":
            return CONFIRM % (n, len(offer["blockers"]), "; ".join(offer["blockers"]), n)

        sha7 = offer["sha"][:7]
        if self.dry_run:
            self._drop(key)
            return "[dry run] #%d would be approved at %s." % (n, sha7)
        try:
            gh.post_review(repo, n, offer["sha"], "APPROVE",
                           "Approved by %s after the agent review of %s" % (self.approver, sha7))
        except GitHubError:
            return "Could not approve #%d: GitHub error, try again." % n
        self._drop(key)
        return "#%d approved at %s." % (n, sha7)

    def _requeue(self, queue, repo, n, live, force=False):
        entry = Entry(repo, n, live["head_sha"], "rereview", live["size"], pushed_at=self.now())
        if force:  # same head as the review that went stale: it is already `done`, so the queue must be told
            queue.offer(entry, force=True)
        else:
            queue.offer(entry)
