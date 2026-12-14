#!/usr/bin/env bash
# av-affected.sh <src-root> <pr.json | changed-path...> — which AudioVerse test suites a PR needs, one per line,
# what the PR changed first, then what uses it:
#   libs/<lib>   a changed lib, or a lib that uses one, that has tests (tests/test_*.py)
#   <app>        a changed app, or an app that uses a changed lib (directly or through another lib)
# Pass each line to av-test.sh as its target. Why each one is listed goes to stderr. Reads only; runs nothing.
# A lib's users are read from the pyproject.toml path dependencies ("x @ ../../libs/<lib>" in an app,
# "x @ ../<lib>" in a lib); commented lines do not count. Exit 2 on bad arguments.
set -uo pipefail
[ "$#" -ge 2 ] || { echo "usage: av-affected.sh <src-root> <pr.json | changed-path...>" >&2; exit 2; }
[ -d "$1/apps" ] || { echo "av-affected: no $1/apps" >&2; exit 2; }
exec python3 - "$@" <<'PY'
import json, os, re, sys

src, args = sys.argv[1], sys.argv[2:]
if len(args) == 1 and args[0].endswith(".json"):
    with open(args[0], encoding="utf-8") as f:
        paths = [x.get("path", "") for x in (json.load(f).get("files") or [])]
else:
    paths = args


def names(kind):
    d = os.path.join(src, kind)
    return sorted(n for n in os.listdir(d) if os.path.isdir(os.path.join(d, n))) if os.path.isdir(d) else []


def deps(kind, name):
    """The libs this app or lib depends on by path, from its pyproject.toml (comments skipped)."""
    pat = re.compile(r"@\s*\.\./\.\./libs/([A-Za-z0-9_.-]+)" if kind == "apps" else r"@\s*\.\./([A-Za-z0-9_.-]+)")
    try:
        with open(os.path.join(src, kind, name, "pyproject.toml"), encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return set()
    return {m for line in text.splitlines() if not line.lstrip().startswith("#") for m in pat.findall(line)}


apps, libs = names("apps"), names("libs")
changed_apps = {p.split("/")[1] for p in paths if p.startswith("apps/") and p.count("/") >= 2} & set(apps)
changed_libs = {p.split("/")[1] for p in paths if p.startswith("libs/") and p.count("/") >= 2} & set(libs)

why = {}                                   # lib -> the changed lib it is listed for
for lib in changed_libs:
    why[lib] = "changed"
grew = True
while grew:                                # libs that use a listed lib, until nothing new is added
    grew = False
    for lib in libs:
        if lib not in why:
            hit = sorted(deps("libs", lib) & set(why))
            if hit:
                why[lib], grew = "uses libs/%s" % hit[0], True

out_apps = {a: "changed" for a in changed_apps}
for app in apps:
    if app not in out_apps:
        hit = sorted(deps("apps", app) & set(why))
        if hit:
            out_apps[app] = "uses libs/%s" % hit[0]


def has_tests(lib):
    for root, _dirs, files in os.walk(os.path.join(src, "libs", lib, "tests")):
        if any(f.startswith("test_") and f.endswith(".py") for f in files):
            return True
    return False


rows = []                                  # (0 changed / 1 a user of a change, 0 lib / 1 app, name, target, why)
for lib in sorted(why):
    if has_tests(lib):
        rows.append((why[lib] != "changed", 0, lib, "libs/" + lib, why[lib]))
    else:
        print("# libs/%s: %s, no tests of its own (its users are listed)" % (lib, why[lib]), file=sys.stderr)
for app in sorted(out_apps):
    rows.append((out_apps[app] != "changed", 1, app, app, out_apps[app]))
for row in sorted(rows):                   # what the PR changed first, then what uses it
    print(row[3])
    print("# %s: %s" % (row[3], row[4]), file=sys.stderr)
PY
