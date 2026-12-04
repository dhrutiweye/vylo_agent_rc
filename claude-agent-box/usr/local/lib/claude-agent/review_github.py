"""GitHub calls for the PR review runner, all through `gh api` (REST, JSON out). Stdlib only.

`run(argv, stdin=None) -> (rc, stdout)` (stdin: str or None; passed only when there is one) runs a command as the owner; in production it adds `runuser -u dhrutiman --`, so this
module never does. A non-zero rc raises GitHubError naming the command's first words, never its output.
"""
import functools
import json
import urllib.parse

PR_VIEW_FIELDS = ("title,body,author,baseRefName,headRefName,headRefOid,files,additions,deletions,labels,"
                  "state,reviews")  # no reviewRequests: a fine-grained token cannot read team reviewers
EVENTS = ("COMMENT", "REQUEST_CHANGES", "APPROVE")


class GitHubError(Exception):
    pass


def _wrapped(fn):
    """An answer that is not the JSON we expect is a GitHubError too, so callers catch one type."""
    @functools.wraps(fn)
    def inner(*a, **kw):
        try:
            return fn(*a, **kw)
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            raise GitHubError("unexpected answer from gh api in %s: %s" % (fn.__name__, type(e).__name__))
    return inner


def _json_stream(text):
    """Parse one JSON value, or several back to back (`gh api --paginate` prints one array per page)."""
    dec, i, out = json.JSONDecoder(), 0, []
    text = text.strip()
    while i < len(text):
        value, i = dec.raw_decode(text, i)
        out.append(value)
        while i < len(text) and text[i].isspace():
            i += 1
    return out


class GitHub:
    def __init__(self, run, owner_login):
        self._run = run
        self.owner = owner_login

    def _call(self, argv, stdin=None):
        rc, out = self._run(argv) if stdin is None else self._run(argv, stdin=stdin)
        if rc != 0:
            raise GitHubError("command failed (rc=%s): %s" % (rc, " ".join(argv[:3])))
        return out

    def _api(self, path, *extra):
        return json.loads(self._call(["gh", "api", path, *extra]))

    @_wrapped
    def pr(self, repo, n):
        d = self._api("repos/%s/pulls/%d" % (repo, n))
        return {"state": d["state"], "merged": bool(d.get("merged")), "draft": bool(d.get("draft")),
                "base": d["base"]["ref"], "author": d["user"]["login"], "head_sha": d["head"]["sha"],
                "title": d["title"], "size": d["additions"] + d["deletions"]}

    @_wrapped
    def pr_view(self, repo, n):
        """The full `gh pr view` JSON the reviewer reads (title, body, files, labels, reviews, ...)."""
        out = self._call(["gh", "pr", "view", str(n), "--repo", repo, "--json", PR_VIEW_FIELDS])
        d = json.loads(out)
        if not isinstance(d, dict):
            raise TypeError("not an object")
        return d

    @_wrapped
    def requested(self, repo):
        # user-review-requested matches only a request that names the owner. review-requested would also match a
        # request to any team the owner is in, and CODEOWNERS asks the Vylo_reviewer team on every PR.
        terms = "is:pr is:open draft:false user-review-requested:%s repo:%s base:master" % (self.owner, repo)
        q = "search/issues?q=" + urllib.parse.quote_plus(terms)  # raw spaces make gh hang
        out = []
        for item in self._api(q).get("items", []):
            p = self.pr(repo, item["number"])
            if p["draft"] or p["author"] == self.owner or p["base"] != "master":
                continue
            out.append({"number": item["number"], "head_sha": p["head_sha"], "author": p["author"],
                        "draft": p["draft"], "base": p["base"], "size": p["size"], "title": p["title"]})
        return out

    @_wrapped
    def checks(self, repo, sha):
        runs = self._api("repos/%s/commits/%s/check-runs" % (repo, sha)).get("check_runs", [])
        return [{"name": r["name"],
                 "state": r.get("conclusion") if r.get("status") == "completed" else r.get("status")}
                for r in runs]

    @_wrapped
    def has_review_at(self, repo, n, sha):
        return self.review_at(repo, n, sha) is not None

    @_wrapped
    def review_at(self, repo, n, sha):
        """The owner's newest submitted review of this head: its link, "" when GitHub gave none, None when there
        is no such review."""
        out = self._call(["gh", "api", "repos/%s/pulls/%d/reviews" % (repo, n), "--paginate"])
        found = None
        for page in _json_stream(out):
            for r in page:
                if r.get("state") == "PENDING":  # an unsubmitted draft is not a review
                    continue
                if (r.get("user") or {}).get("login") == self.owner and r.get("commit_id") == sha:
                    url = r.get("html_url")
                    found = url if isinstance(url, str) and url.startswith("https://github.com/") else ""
        return found

    def post_review(self, repo, n, sha, event, body):
        if event not in EVENTS:
            raise ValueError("event must be one of %s" % (EVENTS,))
        out = self._call(["gh", "api", "-X", "POST", "repos/%s/pulls/%d/reviews" % (repo, n),
                          "-f", "commit_id=%s" % sha, "-f", "event=%s" % event, "-F", "body=@-"], stdin=body)
        try:   # the posted review's own address, for the Chat message; None if GitHub's answer does not say
            url = json.loads(out).get("html_url")
            return url if isinstance(url, str) and url.startswith("https://github.com/") else None
        except (ValueError, AttributeError):
            return None
