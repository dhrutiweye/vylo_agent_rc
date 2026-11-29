#!/usr/bin/env bash
# add-review-user.sh and set-review-token.sh against a throwaway root and stub id/useradd/usermod/chown/runuser/claude on PATH.
# Nothing real is created. Usage: test_review_admin.sh [bundle dir]   (default: this bundle)
R=${1:-$(cd "$(dirname "$0")/.." && pwd)}
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
pass=0; fail=0
ok() { if [ "$1" = 0 ]; then pass=$((pass+1)); else fail=$((fail+1)); echo "FAIL $2"; fi; }
mode() { stat -c %a "$1" 2>/dev/null || stat -f %Lp "$1"; }
export REVIEW_ADMIN_ROOT=$T/root REVIEW_SKIP_ROOT_CHECK=1 REVIEW_LIB=$R/usr/local/lib/claude-agent STUB_LOG=$T/calls.log
mkdir -p "$T/bin" "$T/root/usr/local/share/claude-agent" "$T/root/home"
cp -R "$R/usr/local/share/claude-agent/review" "$T/root/usr/local/share/claude-agent/review"

# stubs: users known to exist are listed in $T/users
cat >"$T/bin/id" <<'S'
#!/usr/bin/env bash
[ "$1" = -u ] && [ $# = 1 ] && { echo 0; exit 0; }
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
cat >"$T/bin/chown" <<'S'
#!/usr/bin/env bash
echo "chown $*" >>"$STUB_LOG"
S
cat >"$T/bin/runuser" <<'S'
#!/usr/bin/env bash
echo "runuser $*" >>"$STUB_LOG"
while [ $# -gt 0 ]; do case "$1" in -u) shift 2 ;; --preserve-environment|-m) shift ;; --) shift; break ;; *) break ;; esac; done
exec "$@"
S
cat >"$T/bin/claude" <<'S'
#!/usr/bin/env bash
echo "claude $*" >>"$STUB_LOG"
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
! grep -qE 'docker|usermod -aG' "$STUB_LOG"; ok $? "never added to the docker group"
[ "$(mode "$H")" = 700 ] && [ "$(mode "$H/.claude")" = 700 ]; ok $? "home and .claude are 700"
SK=$H/.claude/skills/voicelog-pr-review
[ -f "$SK/SKILL.md" ] && [ "$(mode "$SK/SKILL.md")" = 644 ] && [ "$(mode "$SK/scripts/api.sh")" = 755 ] && [ "$(mode "$SK/references")" = 755 ]; ok $? "skill copy: dirs 755, files 644, scripts 755"
grep -q 'chown -R root:root .*voicelog-pr-review' "$STUB_LOG"; ok $? "skill copy is owned by root"
[ -f "$H/.claude/UNATTENDED.md" ]; ok $? "UNATTENDED.md installed"
L=$T/root/var/log/claude-agent/dhrutiman-review.jsonl
[ -f "$L" ] && [ "$(mode "$L")" = 600 ] && grep -q "chown dhrutiman-review:dhrutiman-review $L" "$STUB_LOG"; ok $? "audit log: 600, the review user's"
S0=$T/root/var/lib/claude-review/dhrutiman
[ "$(mode "$S0")" = 711 ] && [ "$(mode "$S0/runs")" = 711 ] && [ "$(mode "$S0/inbox")" = 700 ]; ok $? "runner state: 711, runs 711, inbox 700"
[[ $out == *set-review-token.sh* && $out == *claude-review-runner* ]]; ok $? "prints the next steps"
echo stale >"$SK/old.txt"; : >"$STUB_LOG"
bash "$A" dhrutiman >/dev/null 2>&1; ok $? "second run succeeds"
! grep -q useradd "$STUB_LOG" && [ ! -e "$SK/old.txt" ] && [ -f "$SK/SKILL.md" ]; ok $? "second run: no new user, skill copy refreshed"

echo "== set-review-token.sh"
: >"$STUB_LOG"
for args in "" "Bad" "dhrutiman extra" "--bogus dhrutiman" "nobody"; do
  # shellcheck disable=SC2086
  bash "$S" $args </dev/null >/dev/null 2>&1; [ $? != 0 ]; ok $? "bad arguments '$args' fail"
done
[ ! -s "$STUB_LOG" ]; ok $? "bad arguments never reached Claude"
printf 'bad-token\n' >"$T/tf"
out=$(bash "$S" --token-file "$T/tf" dhrutiman 2>&1); rc=$?
[ $rc = 1 ] && [[ $out == *"Token refused (signin). Nothing was changed."* ]]; ok $? "refused token: exit 1, message ($out)"
[ ! -e "$H/.claude/review-token" ]; ok $? "refused token: nothing stored"
printf 'good-token\n' >"$T/tf"; : >"$STUB_LOG"
out=$(bash "$S" --token-file "$T/tf" dhrutiman 2>&1); ok $? "good token succeeds ($out)"
[ "$(cat "$H/.claude/review-token")" = good-token ] && [ "$(mode "$H/.claude/review-token")" = 600 ]; ok $? "stored in review-token, mode 600"
grep -q "chown dhrutiman-review:dhrutiman-review .*review-token" "$STUB_LOG"; ok $? "owned by the review user"
[ -z "$(ls -A "$H/.claude" | grep '^\.review-token\.')" ]; ok $? "no temp file left"
[[ $out == *"Review token stored"* && $out != *good-token* ]]; ok $? "prints the reminder, never the token"
! grep -q 'good-token' "$STUB_LOG" && ! grep -q 'bad-token' "$STUB_LOG"; ok $? "the token is in no command line (runuser or claude argv)"
grep -q 'claude -p ok --output-format json --max-turns 1' "$STUB_LOG"; ok $? "checked with one tiny claude call"
printf 'good-token\n' | bash "$S" dhrutiman 2>&1 | grep -q 'good-token'; [ $? != 0 ]; ok $? "the hidden prompt path never echoes the token"
printf '\n' >"$T/tf"; bash "$S" --token-file "$T/tf" dhrutiman >/dev/null 2>&1; [ $? != 0 ]; ok $? "an empty token fails"

printf '\n%d passed, %d failed\n' "$pass" "$fail"
[ "$fail" = 0 ]
