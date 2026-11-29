#!/usr/bin/env bash
# add-review-user.sh and set-review-token.sh against a throwaway root and stub id/useradd/usermod/chown/runuser/claude on PATH.
# Nothing real is created. Usage: test_review_admin.sh [bundle dir]   (default: this bundle)
R=${1:-$(cd "$(dirname "$0")/.." && pwd)}
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
pass=0; fail=0
ok() { if [ "$1" = 0 ]; then pass=$((pass+1)); else fail=$((fail+1)); echo "FAIL $2"; fi; }
mode() { stat -c %a "$1" 2>/dev/null || stat -f %Lp "$1"; }
export REVIEW_ADMIN_ROOT=$T/root REVIEW_SKIP_ROOT_CHECK=1 REVIEW_LIB=$R/usr/local/lib/claude-agent STUB_LOG=$T/calls.log
export REVIEW_TEST_PATH=$T/bin:$PATH   # the scripts clear the environment and use a fixed PATH; tests may only swap in the stubs
mkdir -p "$T/bin" "$T/root/usr/local/share/claude-agent" "$T/root/home"
cp -R "$R/usr/local/share/claude-agent/review" "$T/root/usr/local/share/claude-agent/review"
mkdir -p "$T/root/usr/local/bin"
printf '#!/bin/sh\necho "lock-box-rules $*" >>"$STUB_LOG"\n' >"$T/root/usr/local/bin/lock-box-rules"; chmod 755 "$T/root/usr/local/bin/lock-box-rules"

# stubs: users known to exist are listed in $T/users
cat >"$T/bin/id" <<'S'
#!/usr/bin/env bash
[ "$1" = -u ] && [ $# = 1 ] && exec /usr/bin/id -u
[ "$1" = -u ] && shift; grep -qx "$1" "$(dirname "$0")/../users" 2>/dev/null
S
cat >"$T/bin/useradd" <<'S'
#!/usr/bin/env bash
echo "useradd $*" >>"$STUB_LOG"; u=${@: -1}; echo "$u" >>"$(dirname "$0")/../users"; mkdir -p "$REVIEW_ADMIN_ROOT/home/$u"
S
cat >"$T/bin/usermod" <<'S'
#!/usr/bin/env bash
echo "usermod $*" >>"$STUB_LOG"
S
cat >"$T/bin/gpasswd" <<'S'
#!/usr/bin/env bash
echo "gpasswd $*" >>"$STUB_LOG"
exit 3
S
cat >"$T/bin/chown" <<'S'
#!/usr/bin/env bash
echo "chown $*" >>"$STUB_LOG"
S
cat >"$T/bin/runuser" <<'S'
#!/usr/bin/env bash
echo "runuser $*" >>"$STUB_LOG"
while [ $# -gt 0 ]; do case "$1" in -u) shift 2 ;; --) shift; break ;; *) break ;; esac; done
exec "$@"
S
cat >"$T/bin/timeout" <<'S'
#!/usr/bin/env bash
shift; exec "$@"
S
mkdir -p "$T/planted"
for n in runuser python3; do printf '#!/bin/sh\necho PLANTED-%s >>%s/planted.log\n' "$n" "$T" >"$T/planted/$n"; done; chmod +x "$T/planted"/*
cat >"$T/bin/claude" <<S
#!/usr/bin/env bash
env >"$T/claude.env"; echo "claude \$*" >>"$T/claude.argv"
S
cat >>"$T/bin/claude" <<'S'
if [ "${CLAUDE_CODE_OAUTH_TOKEN:-}" = good-token ]; then echo '{"type":"result","is_error":false,"result":"ok"}'
else echo '{"type":"result","is_error":true,"api_error_status":401,"result":"Invalid authentication"}'; exit 1; fi
S
chmod +x "$T/bin/"*
export PATH=$T/bin:$PATH
printf 'dhrutiman\n' >"$T/users"
A=$R/usr/local/bin/add-review-user.sh; S=$R/usr/local/bin/set-review-token.sh

echo "== add-review-user.sh"
for bad in "" "Bad" "x" "no such" "../etc" "nobody-here"; do
  bash "$A" "$bad" >/dev/null 2>&1; [ $? != 0 ]; ok $? "bad or unknown owner '$bad' fails"
done
bash "$A" >/dev/null 2>&1; [ $? != 0 ]; ok $? "no owner fails"
bash "$A" dhrutiman extra >/dev/null 2>&1; [ $? != 0 ]; ok $? "an extra argument fails"
[ ! -s "$STUB_LOG" ]; ok $? "failed runs created nothing"
out=$(bash "$A" dhrutiman 2>&1); ok $? "first run succeeds ($out)"
H=$T/root/home/dhrutiman-review
grep -q 'useradd -m -s /bin/bash' "$STUB_LOG" && grep -q 'usermod -L dhrutiman-review' "$STUB_LOG"; ok $? "user created, password locked"
! grep -qE 'usermod -aG|gpasswd -a|adduser .*docker' "$STUB_LOG"; ok $? "REVIEW_STACK off (no env file): never added to the docker group"
[[ $out == *"REVIEW_STACK=1"* ]]; ok $? "off: prints how to turn the stack on"
[ "$(mode "$H")" = 700 ]; ok $? "the review home is 700"
[ ! -e "$H/.claude" ] && [ -z "$(ls -A "$H")" ]; ok $? "nothing created under the review home (no .claude, no skill copy)"
! grep -q "$H" "$STUB_LOG" || ! grep -E "chown .*$H" "$STUB_LOG" >/dev/null; ok $? "root never chowned anything in the review home"
L=$T/root/var/log/claude-agent/dhrutiman-review.jsonl
[ -f "$L" ] && [ "$(mode "$L")" = 600 ] && grep -q "chown dhrutiman-review:dhrutiman-review $L" "$STUB_LOG"; ok $? "audit log: 600, the review user's"
S0=$T/root/var/lib/claude-review/dhrutiman
[ "$(mode "$S0")" = 711 ] && [ "$(mode "$S0/runs")" = 711 ] && [ "$(mode "$S0/inbox")" = 700 ]; ok $? "runner state: 711, runs 711, inbox 700"
[[ $out == *set-review-token.sh* && $out == *claude-review-runner* ]]; ok $? "prints the next steps"
grep -q "^lock-box-rules dhrutiman-review$" "$STUB_LOG"; ok $? "box rules locked into the review user's settings (org plans skip /etc managed settings)"
mkdir -p "$H/.local/bin"; cp "$T/planted"/* "$H/.local/bin/"; : >"$STUB_LOG"
bash "$A" dhrutiman >/dev/null 2>&1; ok $? "second run succeeds"
! grep -q useradd "$STUB_LOG"; ok $? "second run: no new user"
[ ! -e "$T/planted.log" ]; ok $? "add-review-user.sh ran none of the planted programs"

ENVF=$T/root/etc/claude-code/review-runner.env; mkdir -p "$(dirname "$ENVF")"
for off in "REVIEW_STACK=0" "# REVIEW_STACK=1" "REVIEW_STACK=maybe" ""; do
  printf '%s\n' "$off" >"$ENVF"; : >"$STUB_LOG"; bash "$A" dhrutiman >/dev/null 2>&1
  ! grep -qE 'usermod -aG|gpasswd -a|adduser .*docker' "$STUB_LOG"; ok $? "REVIEW_STACK off ('$off'): never added to the docker group"
  grep -q '^gpasswd -d dhrutiman-review docker$' "$STUB_LOG"; ok $? "REVIEW_STACK off ('$off'): removed from the docker group (a failing gpasswd is tolerated)"
done
for on in "REVIEW_STACK=1" "REVIEW_STACK = true" "REVIEW_STACK=YES"; do
  printf 'REVIEW_DRY_RUN=1\n%s\n' "$on" >"$ENVF"; : >"$STUB_LOG"; out=$(bash "$A" dhrutiman 2>&1)
  grep -q '^usermod -aG docker dhrutiman-review$' "$STUB_LOG"; ok $? "REVIEW_STACK on ('$on'): added to the docker group"
  [[ $out == *"dhrutiman-review is in the docker group"* && $out == *"R1b"* ]]; ok $? "on: prints the docker note"
done
rm -f "$ENVF"; : >"$STUB_LOG"

echo "== set-review-token.sh"
: >"$STUB_LOG"; rm -f "$T/claude.env" "$T/claude.argv"
for args in "" "Bad" "dhrutiman extra" "--bogus dhrutiman" "nobody"; do
  # shellcheck disable=SC2086
  bash "$S" $args </dev/null >/dev/null 2>&1; [ $? != 0 ]; ok $? "bad arguments '$args' fail"
done
[ ! -s "$STUB_LOG" ]; ok $? "bad arguments never reached Claude"
printf 'bad-token\n' >"$T/tf"; chmod 600 "$T/tf"
out=$(bash "$S" --token-file "$T/tf" dhrutiman 2>&1); rc=$?
[ $rc = 1 ] && [[ $out == *"Token refused (signin). Nothing was changed."* ]]; ok $? "refused token: exit 1, message ($out)"
[ ! -e "$S0/review-token" ]; ok $? "refused token: nothing stored"
printf 'good-token\n' >"$T/tf"; chmod 600 "$T/tf"; : >"$STUB_LOG"; rm -f "$T/claude.env"
export ANTHROPIC_API_KEY=root-secret-key SOME_ROOT_VAR=leak
out=$(bash "$S" --token-file "$T/tf" dhrutiman 2>&1); ok $? "good token succeeds ($out)"
[ "$(cat "$S0/review-token")" = good-token ] && [ "$(mode "$S0/review-token")" = 600 ]; ok $? "stored root-only in the state folder, mode 600"
[ ! -e "$H/.claude" ]; ok $? "nothing written under the review home"
[ -z "$(ls -A "$S0" | grep '^\.review-token\.')" ]; ok $? "no temp file left"
[ -f "$T/claude.env" ] && ! grep -qE 'ANTHROPIC_API_KEY|SOME_ROOT_VAR|root-secret' "$T/claude.env"; ok $? "root's environment never reaches the validation child"
grep -q '^CLAUDE_CODE_OAUTH_TOKEN=good-token$' "$T/claude.env" && grep -q "^HOME=$H\$" "$T/claude.env"; ok $? "the child gets the token and the review user's own HOME"
[ ! -e "$T/planted.log" ]; ok $? "a planted runuser/python3 in the review user's .local/bin was never run by root"
chmod 640 "$T/tf"; bash "$S" --token-file "$T/tf" dhrutiman >/dev/null 2>&1; [ $? != 0 ]; ok $? "a group-readable token file is refused"
chmod 604 "$T/tf"; bash "$S" --token-file "$T/tf" dhrutiman >/dev/null 2>&1; [ $? != 0 ]; ok $? "a world-readable token file is refused"
chmod 600 "$T/tf"
mv "$S0" "$S0.real"; ln -s "$S0.real" "$S0"; bash "$S" --token-file "$T/tf" dhrutiman >/dev/null 2>&1; [ $? != 0 ]; ok $? "a symlinked state folder is refused"
rm "$S0"; mv "$S0.real" "$S0"
[[ $out == *"Review token stored"* && $out != *good-token* ]]; ok $? "prints the reminder, never the token"
! grep -q 'good-token' "$STUB_LOG" && ! grep -q 'bad-token' "$STUB_LOG" && ! grep -q 'token' "$T/claude.argv"; ok $? "the token is in no command line (runuser or claude argv)"
grep -q 'claude -p ok --output-format json --max-turns 1' "$T/claude.argv"; ok $? "checked with one tiny claude call"
printf 'good-token\n' | bash "$S" dhrutiman 2>&1 | grep -q 'good-token'; [ $? != 0 ]; ok $? "the hidden prompt path never echoes the token"
printf '\n' >"$T/tf"; bash "$S" --token-file "$T/tf" dhrutiman >/dev/null 2>&1; [ $? != 0 ]; ok $? "an empty token fails"

printf '\n%d passed, %d failed\n' "$pass" "$fail"
[ "$fail" = 0 ]
