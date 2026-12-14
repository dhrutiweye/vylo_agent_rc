#!/usr/bin/env bash
# set-review-llm-key.sh against a throwaway state dir and a fake local gateway. Nothing real is touched.
R=${1:-$(cd "$(dirname "$0")/.." && pwd)}
S=$R/usr/local/bin/set-review-llm-key.sh
T=$(mktemp -d); trap 'rm -rf "$T"; [ -n "$SRV" ] && kill "$SRV" 2>/dev/null' EXIT
pass=0; fail=0; SRV=""
ok() { if [ "$1" = 0 ]; then pass=$((pass+1)); else fail=$((fail+1)); echo "FAIL $2"; fi; }
mode() { stat -c %a "$1" 2>/dev/null || stat -f %Lp "$1"; }
export TEST_NO_ROOT=1 REVIEW_STATE_DIR=$T/state
KEY=sk-test-key-123
printf '%s\nsecond line\n' "$KEY" >"$T/keyfile"

# fake gateway: answers the status in $T/status, logs headers and body of each request
cat >"$T/gw.py" <<'PY'
import sys, http.server
T = sys.argv[1]
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_POST(self):
        n = int(self.headers.get("content-length") or 0); body = self.rfile.read(n)
        with open(T + "/seen", "a") as f:
            f.write("%s|%s|%s|%s\n" % (self.path, self.headers.get("x-api-key"), self.headers.get("authorization"), body.decode()))
        code = int(open(T + "/status").read())
        self.send_response(code); self.send_header("content-length", "2"); self.end_headers(); self.wfile.write(b"{}")
s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
open(T + "/port", "w").write(str(s.server_address[1]))
s.serve_forever()
PY
python3 "$T/gw.py" "$T" & SRV=$!
for _ in $(seq 50); do [ -s "$T/port" ] && break; sleep 0.1; done
UP=http://127.0.0.1:$(cat "$T/port")
dest=$T/state/dhrutiman/staging-litellm-key

echo 200 >"$T/status"
out=$("$S" dhrutiman --key-file "$T/keyfile" --upstream "$UP" 2>&1); ok $? "200 accepts: $out"
[ "$(cat "$dest")" = "$KEY" ]; ok $? "key written, first line only"
[ "$(mode "$dest")" = 600 ]; ok $? "mode 600"
ls "$T/state/dhrutiman" | grep -q '^\.staging'; [ $? != 0 ]; ok $? "no temp file left"
grep -q '^/v1/messages|sk-test-key-123|Bearer sk-test-key-123|.*bedrock-global-anthropic-claude-haiku-4-5.*"max_tokens":1' "$T/seen"; ok $? "one tiny /v1/messages call with the key in headers"
grep -q "$KEY" <<<"$out"; [ $? != 0 ]; ok $? "key not echoed"

echo 401 >"$T/status"; rm "$dest"
"$S" dhrutiman --key-file "$T/keyfile" --upstream "$UP" >/dev/null 2>&1; [ $? != 0 ]; ok $? "401 refuses"
[ ! -e "$dest" ]; ok $? "401 writes nothing"
echo 403 >"$T/status"
"$S" dhrutiman --key-file "$T/keyfile" --upstream "$UP" --yes >/dev/null 2>&1; [ $? != 0 ] && [ ! -e "$dest" ]; ok $? "403 refuses even with --yes"
echo 500 >"$T/status"
"$S" dhrutiman --key-file "$T/keyfile" --upstream "$UP" >/dev/null 2>&1 </dev/null; [ $? != 0 ] && [ ! -e "$dest" ]; ok $? "500 refuses without --yes"
"$S" dhrutiman --key-file "$T/keyfile" --upstream "$UP" --yes >/dev/null 2>&1; [ $? = 0 ] && [ -f "$dest" ]; ok $? "500 writes with --yes"

# replacing an existing key
printf 'other-key\n' >"$T/k2"; echo 200 >"$T/status"
"$S" dhrutiman --key-file "$T/k2" --upstream "$UP" >/dev/null 2>&1; [ "$(cat "$dest")" = other-key ]; ok $? "replaces the key"

# argument and key checks
"$S" 'bad owner' --key-file "$T/keyfile" >/dev/null 2>&1; [ $? != 0 ]; ok $? "bad owner refused"
"$S" >/dev/null 2>&1; [ $? != 0 ]; ok $? "owner required"
: >"$T/empty"; "$S" dhrutiman --key-file "$T/empty" --upstream "$UP" >/dev/null 2>&1; [ $? != 0 ]; ok $? "empty key refused"
printf 'bad"key\n' >"$T/bad"; "$S" dhrutiman --key-file "$T/bad" --upstream "$UP" >/dev/null 2>&1; [ $? != 0 ]; ok $? "odd characters refused"
"$S" dhrutiman --key-file "$T/keyfile" --upstream "http://x/path" >/dev/null 2>&1; [ $? != 0 ]; ok $? "upstream with a path refused"
# the key never reaches a command line
grep -nE 'curl[^\n]*\$KEY|--data[^\n]*\$KEY|-H "x-api-key' "$S" >/dev/null; [ $? != 0 ]; ok $? "script never puts the key in argv"

printf '\n%d passed, %d failed\n' "$pass" "$fail"
[ "$fail" = 0 ]
