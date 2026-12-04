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
import tarfile
import urllib.parse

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
        with open(path, encoding="utf-8") as f:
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
            raise PrepareError("jira request failed (%s): %s" % (type(e).__name__, path.split("?")[0])) from None

    def context(self, key):
        try:
            return self._context(key)
        except (KeyError, TypeError, AttributeError, ValueError):
            raise PrepareError("unexpected answer from jira for %s" % key) from None

    def _context(self, key):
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


def _refuse(member):
    raise PrepareError("unsafe archive member refused: %s" % member)


def _line(text):
    return str(text).replace("\r", "\\r").replace("\n", "\\n")


def _checked_members(tar):
    """(files to extract, ["name -> target", ...] for the links left out), or PrepareError naming the first bad member.

    Links are never extracted: with none on disk nothing can be written through one, and no link target is ever
    resolved. Absolute or `..` names, devices and fifos refuse the whole archive (the member's name only is
    reported). Owners and setuid/setgid/sticky bits are dropped from what is returned.
    """
    keep, links = [], []
    for m in tar.getmembers():
        if os.path.isabs(m.name) or ".." in m.name.split("/"):
            _refuse(m.name)
        if m.isdev() or m.isfifo():
            _refuse(m.name)
        if m.issym() or m.islnk():
            links.append("%s -> %s" % (_line(m.name), _line(m.linkname)))
            continue
        m.uid = m.gid = 0
        m.uname = m.gname = ""
        m.mode &= 0o777
        keep.append(m)
    return keep, links


def extract_tree(tar_path, dest):
    """Unpack the owner's `git archive` into dest without trusting it (the PR's author chose its contents).

    Returns the symlinks and hardlinks it skipped, as "name -> target" lines.
    """
    try:
        with tarfile.open(tar_path, "r:") as tar:
            members, links = _checked_members(tar)
            if getattr(tarfile, "data_filter", None) is not None:
                tar.extractall(dest, members=members, filter="data")  # defence in depth for regular files
            else:
                kw = {"filter": "fully_trusted"} if hasattr(tarfile, "fully_trusted_filter") else {}
                tar.extractall(dest, members=members, **kw)
        return links
    except tarfile.FilterError as e:
        _refuse(getattr(getattr(e, "tarinfo", None), "name", "?"))
    except (tarfile.TarError, OSError) as e:
        raise PrepareError("could not unpack the source archive (%s)" % type(e).__name__) from None


def prepare(entry, gh, jira, run, root, owner="dhrutiman", review_user="dhrutiman-review", cache_dir=None,
            voicelog_master=False):
    name = entry.repo.split("/", 1)[1]
    sha7 = entry.sha[:7]
    as_owner = ["runuser", "-u", owner, "--"]

    def sh(argv):
        return _check(run(argv), argv)

    def own(argv):
        return sh(as_owner + argv)

    cache_dir = cache_dir or "/home/%s/.cache/review-src" % owner
    clone = os.path.join(cache_dir, name + ".git")
    if not os.path.isdir(clone):
        # seed from the box's mirror when it has one under the repo's name (fast), else from GitHub itself
        mirror = "%s/%s.git" % (MIRRORS, name)
        own(["git", "clone", "--bare", mirror if os.path.isdir(mirror) else "https://github.com/%s.git" % entry.repo,
             clone])
        own(["git", "-C", clone, "remote", "set-url", "origin", "https://github.com/%s.git" % entry.repo])
    # the PR's own .gitattributes must not drop or rewrite files in the archive the reviewer reads
    own(["mkdir", "-p", os.path.join(clone, "info")])
    _check(run(as_owner + ["tee", os.path.join(clone, "info", "attributes")],
               stdin="* -export-ignore -export-subst\n"), ["tee", "info/attributes"])
    own(["git", "-C", clone, "fetch", "origin", "+refs/pull/%d/head:refs/review/%d" % (entry.pr, entry.pr),
         "+refs/heads/master:refs/remotes/origin/master"])

    run_dir = os.path.join(root, "%s-%d-%s" % (name, entry.pr, sha7))
    if os.path.exists(run_dir):
        shutil.rmtree(run_dir)
    src = os.path.join(run_dir, "in", "src")
    os.makedirs(src)
    os.makedirs(os.path.join(run_dir, "out"))

    tar = os.path.join(cache_dir, "%s-%s.tar" % (name, sha7))
    own(["git", "-C", clone, "archive", "--format=tar", "--output=" + tar, entry.sha])
    try:
        links = extract_tree(tar, src)
    finally:
        try:
            os.remove(tar)
        except OSError:
            pass
    if voicelog_master:   # the voiceLog stack an AudioVerse PR is run against: master, never the PR's own tree
        vl = os.path.join(run_dir, "in", "voicelog-master")
        os.makedirs(vl)
        vtar = os.path.join(cache_dir, "voiceLog-master-%s.tar" % sha7)
        own(["git", "-C", MIRRORS + "/voiceLog.git", "archive", "--format=tar", "--output=" + vtar, "refs/heads/master"])
        try:
            extract_tree(vtar, vl)
        finally:
            try:
                os.remove(vtar)
            except OSError:
                pass
    # The PR's own Claude config is data, never config: a hook or MCP server in it would run in the review session.
    aside = os.path.join(run_dir, "in", "pr-claude")
    for item in (".claude", ".mcp.json"):
        path = os.path.join(src, item)
        if os.path.lexists(path):
            os.makedirs(aside, exist_ok=True)
            os.rename(path, os.path.join(aside, item))

    diff = own(["git", "-C", clone, "diff", "origin/master...%s" % entry.sha])
    pr = gh.pr_view(entry.repo, entry.pr)
    try:
        checks = gh.checks(entry.repo, entry.sha)
    except Exception as e:  # noqa: BLE001 - a token without Checks: read must not stop the review
        if type(e).__name__ != "GitHubError":
            raise
        checks = {"unavailable": "the box's GitHub token cannot read CI checks"}
    files = {"pr.json": pr, "checks.json": checks}
    m = VOIC_KEY.search(pr.get("title") or "")
    files["jira.json"] = jira.context(m.group(0)) if m else {}
    with open(os.path.join(run_dir, "in", "diff.patch"), "w", encoding="utf-8", errors="replace") as f:
        f.write(diff)
    with open(os.path.join(run_dir, "in", "links.txt"), "w", encoding="utf-8", errors="replace") as f:
        f.write("".join(l + "\n" for l in links))
    for fname, data in files.items():
        with open(os.path.join(run_dir, "in", fname), "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)

    sh(["chown", "-R", "root:" + review_user, run_dir])
    sh(["chmod", "-R", "u=rwX,g=rX,o=", run_dir])
    out = os.path.join(run_dir, "out")
    sh(["chown", "%s:%s" % (review_user, review_user), out])
    sh(["chmod", "700", out])
    return run_dir
