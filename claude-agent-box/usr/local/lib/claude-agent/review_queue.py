"""The PR review queue: which pull request gets reviewed next, one run at a time. Stdlib only.

State is one JSON file. Every call re-reads it and every change rewrites it (temp file + os.replace, mode 600), so a
restart loses nothing; recover() turns a run the restart cut off back into a queued one.

Order: push (a colleague asked) before github (a review was requested there) before rereview (a PR already
reviewed got a new head); within a source the smaller diff first, then the older entry. A rereview waits until its
head has been quiet for the debounce.
"""
import dataclasses
import json
import logging
import os
import time
from dataclasses import dataclass
from typing import Optional

log = logging.getLogger("claude-review-runner")

PRIORITY = {"push": 0, "github": 1, "rereview": 2}
ACTIVE = ("queued", "running")


@dataclass
class Entry:
    repo: str
    pr: int
    sha: str
    source: str                      # "push" | "github" | "rereview"
    size: int                        # additions + deletions
    requested_by: Optional[str] = None
    status: str = "queued"           # queued | running | done | failed | cancelled
    attempts: int = 0
    queued_at: Optional[float] = None
    pushed_at: Optional[float] = None  # when the head last changed; defaults to queued_at

    def __post_init__(self):
        if self.pushed_at is None:
            self.pushed_at = self.queued_at


class Queue:
    def __init__(self, path, now=time.time):
        self.path, self.now = path, now

    # ------------------------------------------------------------------ storage
    def _load(self):
        try:
            with open(self.path) as f:
                raw = json.load(f)["entries"]
            names = {f.name for f in dataclasses.fields(Entry)}
            return [Entry(**{k: v for k, v in d.items() if k in names}) for d in raw]
        except FileNotFoundError:
            return []
        except (OSError, ValueError, KeyError, TypeError) as e:
            log.warning("queue file %s is unreadable or corrupt (%s); starting from an empty queue",
                        self.path, type(e).__name__)
            return []

    def _save(self, entries):
        directory = os.path.dirname(self.path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"entries": [dataclasses.asdict(e) for e in entries]}, f, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    def entries(self):
        return self._load()

    # ------------------------------------------------------------------ changes
    def offer(self, entry, force=False):
        """"added", "duplicate" (this head is already queued, running or reviewed) or "replaced" (a new head for a
        PR that was queued or running: the old entry is cancelled). force=True lets a head that was already
        reviewed (done) be queued again; a queued or running one is still a duplicate."""
        entries = self._load()
        same = [e for e in entries if (e.repo, e.pr) == (entry.repo, entry.pr)]
        if any(e.sha == entry.sha and e.status in (ACTIVE if force else ACTIVE + ("done",)) for e in same):
            return "duplicate"
        entry.status = "queued"
        if entry.queued_at is None:
            entry.queued_at = self.now()
        if entry.pushed_at is None:
            entry.pushed_at = entry.queued_at
        replaced = False
        for e in same:
            if e.status in ACTIVE:
                e.status, replaced = "cancelled", True
        entries.append(entry)
        self._save(entries)
        return "replaced" if replaced else "added"

    def mark(self, repo, pr, sha, status):
        entries = self._load()
        for e in entries:
            if (e.repo, e.pr, e.sha) == (repo, pr, sha) and e.status in ACTIVE:
                e.status = status
                if status == "running":
                    e.attempts += 1
                break
        else:
            return
        self._save(entries)

    def recover(self):
        entries = self._load()
        for e in entries:
            if e.status == "running":
                e.status = "queued"
        self._save(entries)

    def prune(self, max_age_s):
        """Forget done, failed and cancelled entries queued more than max_age_s ago; returns the entries dropped."""
        entries = self._load()
        now = self.now()
        kept = [e for e in entries
                if e.status in ACTIVE or e.queued_at is None or now - e.queued_at <= max_age_s]
        dropped = [e for e in entries if e not in kept]
        if dropped:
            self._save(kept)
        return dropped

    # ------------------------------------------------------------------ questions
    def next_ready(self, debounce_s):
        entries = self._load()
        if any(e.status == "running" for e in entries):
            return None
        now = self.now()
        ready = [e for e in entries if e.status == "queued"
                 and (e.source != "rereview" or now - e.pushed_at >= debounce_s)]
        if not ready:
            return None
        return min(ready, key=lambda e: (PRIORITY.get(e.source, len(PRIORITY)), e.size, e.queued_at))

    def reviewed_sha(self, repo, pr):
        for e in reversed(self._load()):
            if (e.repo, e.pr) == (repo, pr) and e.status == "done":
                return e.sha
        return None

    def open_reviewed(self):
        entries = self._load()
        busy = {(e.repo, e.pr) for e in entries if e.status in ACTIVE}
        latest = {}
        for e in entries:
            if e.status == "done":
                latest[(e.repo, e.pr)] = e.sha
        return [(r, p, s) for (r, p), s in latest.items() if (r, p) not in busy]
