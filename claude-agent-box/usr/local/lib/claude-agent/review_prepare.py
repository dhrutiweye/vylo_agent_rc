"""The run folder for one PR review: everything the untrusted review session reads, fetched with the owner's tokens.

prepare() lays out <root>/<name>-<pr>-<sha7>/ with in/ (pr.json, diff.patch, checks.json, jira.json, src/) readable by
the review user and an empty out/ writable by it alone. `run(argv, stdin=None) -> (rc, stdout)` runs as root; every
owner command (git, gh) is prefixed here with `runuser -u <owner> --`. A failed command raises PrepareError naming
its first words, never its output. Stdlib only.
"""
import json
import os
import re
import shutil
import urllib.parse

CACHE_DIR = "/home/dhrutiman/.cache/review-src"
MIRRORS = "/srv/vylo/mirrors"
VOIC_KEY = re.compile(r"\bVOIC-\d+\b")


class PrepareError(Exception):
    pass


class Jira:
    """Read-only Jira lookups. `env` has WE_ATLASSIAN_URL/USERNAME/TOKEN; `http(url) -> dict` does an authenticated GET."""

    def __init__(self, env, http=None):
        self.env = env
        self._http = http or self._urllib_get

    @classmethod
    def from_file(cls, path, http=None):
        env = {}
        with open(path) as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                if k.startswith("export "):
                    k = k[len("export "):].strip()
                v = v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
                    v = v[1:-1]
                env[k] = v
        return cls(env, http)

    def _urllib_get(self, url):
        import base64
        import urllib.request
        cred = "%s:%s" % (self.env["WE_ATLASSIAN_USERNAME"], self.env["WE_ATLASSIAN_TOKEN"])
        req = urllib.request.Request(url, headers={
            "Authorization": "Basic " + base64.b64encode(cred.encode()).decode(), "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode())

    def _get(self, path):
        url = self.env["WE_ATLASSIAN_URL"].rstrip("/") + path
        try:
            return self._http(url)
        except Exception as e:  # the token is in the headers, so say only the type
            raise PrepareError("jira request failed (%s): %s" % (type(e).__name__, path.split("?")[0]))

    def context(self, key):
        issue = self._get("/rest/api/3/issue/%s?fields=summary,status,issuetype,labels,assignee,parent" % key)
        parent_ref = (issue.get("fields") or {}).get("parent")
        if not parent_ref:
            return {"key": key, "issue": issue, "parent": None, "frontend_subtasks": []}
        pkey = parent_ref["key"]
        parent = self._get("/rest/api/3/issue/%s?fields=summary,status,issuetype,labels,assignee,parent" % pkey)
        jql = urllib.parse.quote_plus("parent = %s AND labels = frontend" % pkey)
        found = self._get("/rest/api/3/search/jql?jql=%s&fields=summary,labels,assignee" % jql)
        subtasks = [{"key": i["key"], "labels": (i.get("fields") or {}).get("labels") or [],
                     "assignee": ((i.get("fields") or {}).get("assignee") or {}).get("displayName")}
                    for i in found.get("issues", [])]
        return {"key": key, "issue": issue, "parent": parent, "frontend_subtasks": subtasks}


def _check(rc_out, argv):
    rc, out = rc_out
    if rc != 0:
        raise PrepareError("command failed (rc=%s): %s" % (rc, " ".join(argv[:3])))
    return out


def prepare(entry, gh, jira, run, root, owner="dhrutiman", review_user="dhrutiman-review"):
    name = entry.repo.split("/", 1)[1]
    sha7 = entry.sha[:7]
    as_owner = ["runuser", "-u", owner, "--"]

    def sh(argv):
        return _check(run(argv), argv)

    def own(argv):
        return sh(as_owner + argv)

    clone = os.path.join(CACHE_DIR, name + ".git")
    if not os.path.isdir(clone):
        own(["git", "clone", "--bare", "%s/%s.git" % (MIRRORS, name), clone])
        own(["git", "-C", clone, "remote", "set-url", "origin", "https://github.com/%s.git" % entry.repo])
    own(["git", "-C", clone, "fetch", "origin", "+refs/pull/%d/head:refs/review/%d" % (entry.pr, entry.pr),
         "+refs/heads/master:refs/remotes/origin/master"])

    run_dir = os.path.join(root, "%s-%d-%s" % (name, entry.pr, sha7))
    if os.path.exists(run_dir):
        shutil.rmtree(run_dir)
    src = os.path.join(run_dir, "in", "src")
    os.makedirs(src)
    os.makedirs(os.path.join(run_dir, "out"))

    tar = os.path.join(CACHE_DIR, "%s-%s.tar" % (name, sha7))
    own(["git", "-C", clone, "archive", "--format=tar", "--output=" + tar, entry.sha])
    try:
        sh(["tar", "-xf", tar, "-C", src, "--no-same-owner"])
    finally:
        try:
            os.remove(tar)
        except OSError:
            pass

    diff = own(["git", "-C", clone, "diff", "origin/master...%s" % entry.sha])
    pr = gh.pr_view(entry.repo, entry.pr)
    files = {"pr.json": pr, "checks.json": gh.checks(entry.repo, entry.sha)}
    m = VOIC_KEY.search(pr.get("title") or "")
    files["jira.json"] = jira.context(m.group(0)) if m else {}
    with open(os.path.join(run_dir, "in", "diff.patch"), "w") as f:
        f.write(diff)
    for fname, data in files.items():
        with open(os.path.join(run_dir, "in", fname), "w") as f:
            json.dump(data, f, indent=2)

    sh(["chown", "-R", "root:" + review_user, run_dir])
    sh(["chmod", "-R", "u=rwX,g=rX,o=", run_dir])
    out = os.path.join(run_dir, "out")
    sh(["chown", "%s:%s" % (review_user, review_user), out])
    sh(["chmod", "700", out])
    return run_dir
