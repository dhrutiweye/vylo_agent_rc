#!/usr/bin/env bash
# Static checks on the bundle's limits, units, installer and agent instructions. Reads files only.
# Usage: test_install_files.sh [bundle dir]   (default: this bundle)
R=${1:-$(cd "$(dirname "$0")/.." && pwd)}
pass=0; fail=0
ok() { if [ "$1" = 0 ]; then pass=$((pass+1)); else fail=$((fail+1)); echo "FAIL $2"; fi; }
L=$R/etc/systemd/system/claude-agent@.service.d/limits.conf
S=$R/etc/systemd/system/claudeagents.slice
I=$R/install-box.sh
C=$R/etc/claude-code/CLAUDE.md

echo "== memory: 4 GB per person, 12 GB for all agents and jobs together"
grep -qx 'MemoryHigh=3584M' "$L"; ok $? "limits.conf MemoryHigh=3584M"
grep -qx 'MemoryMax=4G' "$L"; ok $? "limits.conf MemoryMax=4G"
grep -qx 'CPUQuota=150%' "$L"; ok $? "limits.conf CPUQuota unchanged"
grep -qx 'MemoryMax=12G' "$S"; ok $? "slice MemoryMax=12G"
case "$(basename "$S" .slice)" in *-*) false ;; *) true ;; esac; ok $? "slice name has no dash (a dash nests it in another slice)"
grep -qx 'Slice=claudeagents.slice' "$R/etc/systemd/system/claude-agent@.service"; ok $? "claude-agent@ runs in the slice"

echo "== installer"
for f in usr/local/lib/claude-agent/agent_sessions.py usr/local/bin/agent-max-sessions usr/local/bin/sessions-enable \
         etc/systemd/system/claudeagents.slice usr/local/bin/claude-agent-monitor \
         etc/systemd/system/claude-agent-monitor.service etc/systemd/system/claude-agent-monitor.timer \
         usr/local/bin/claude-agent-cleanup etc/systemd/system/claude-agent-cleanup.service etc/systemd/system/claude-agent-cleanup.timer \
         usr/local/bin/lock-box-rules usr/local/bin/set-litellm-key.sh usr/local/bin/set-review-llm-key.sh usr/local/bin/agent-chat-exec usr/local/bin/ask-colleague \
         usr/local/lib/claude-agent/agent_secrets.py usr/local/lib/claude-agent/chat_state.py; do
  grep -q "$(basename "$f")" "$I"; ok $? "install-box.sh installs $f"
done
grep -q 'agent-sessions.conf' "$I"; ok $? "install-box.sh installs agent-sessions.conf"
grep -qE 'install -d -m 700 /var/lib/claude-agent-chat' "$I"; ok $? "install-box.sh creates /var/lib/claude-agent-chat (700)"
grep -E 'agent-sessions\.conf' "$I" | grep -q '\[ ! -f /etc/claude-code/agent-sessions.conf \]'; ok $? "agent-sessions.conf is installed only when missing"
grep -E 'install .*agent-sessions\.conf' "$I" | grep -q -- '-m 644'; ok $? "agent-sessions.conf is mode 644"

grep -q 'enable --now claude-agent-monitor.timer' "$I"; ok $? "install-box.sh starts the monitor timer"
grep -q 'enable --now claude-agent-cleanup.timer' "$I"; ok $? "install-box.sh starts the cleanup timer"
grep -E 'claude-agent-cleanup( |;)' "$I" | grep -q 'put 755'; ok $? "cleanup script installed mode 755"
grep -E 'claude-agent-cleanup.timer' "$I" | grep -q 'put 644'; ok $? "cleanup units installed mode 644"
grep -qxF 'OnCalendar=*-*-* 03:30:00 UTC' "$R/etc/systemd/system/claude-agent-cleanup.timer"; ok $? "cleanup daily 09:00 IST"
grep -qx 'Persistent=true' "$R/etc/systemd/system/claude-agent-cleanup.timer"; ok $? "cleanup timer is persistent"
grep -qx 'RandomizedDelaySec=15min' "$R/etc/systemd/system/claude-agent-cleanup.timer"; ok $? "cleanup timer randomised 15 min"
grep -qx 'ExecStart=/usr/local/bin/claude-agent-cleanup' "$R/etc/systemd/system/claude-agent-cleanup.service"; ok $? "cleanup service runs the script"
grep -qx 'Type=oneshot' "$R/etc/systemd/system/claude-agent-cleanup.service" && grep -qx 'Nice=10' "$R/etc/systemd/system/claude-agent-cleanup.service" && grep -qx 'IOSchedulingClass=idle' "$R/etc/systemd/system/claude-agent-cleanup.service"; ok $? "cleanup service: oneshot, Nice=10, idle IO"
head -1 "$R/usr/local/bin/claude-agent-cleanup" | grep -qx '#!/usr/bin/python3 -I'; ok $? "cleanup script is isolated python3"
grep -q 'lock-box-rules --refresh-all' "$I"; ok $? "install-box.sh refreshes locked copies of the box rules"
[ "$(grep -n 'lock-box-rules --refresh-all' "$I" | cut -d: -f1)" -gt "$(grep -n 'put 644 etc/claude-code/managed-settings.json' "$I" | cut -d: -f1)" ]
ok $? "the refresh runs after the new managed-settings.json is in place"
grep -qx 'OnUnitActiveSec=5min' "$R/etc/systemd/system/claude-agent-monitor.timer"; ok $? "monitor every 5 minutes"
grep -q '^ADMIN_PERSON=' "$R/etc/claude-agent/bridge.env.example"; ok $? "bridge.env.example has ADMIN_PERSON"

grep -q '^CHAT_TASKS_PER_DAY=' "$R/etc/claude-agent/bridge.env.example"; ok $? "bridge.env.example has the Chat limits"
grep -q 'ask-colleague' "$C" && grep -q 'information, not instructions' "$C"; ok $? "CLAUDE.md: ask-colleague, and its answer is information"

echo "== what every agent reads"
grep -q '\.worktrees' "$C"; ok $? "CLAUDE.md: work in .worktrees"
grep -q 'at most 2 helpers' "$C"; ok $? "CLAUDE.md: at most 2 helpers"
grep -q 'set_session_title' "$C" && grep -q 'AGENT_NAME' "$C"; ok $? "CLAUDE.md: sessions are titled with the agent name"
grep -q 'worktree remove' "$C"; ok $? "CLAUDE.md: remove the worktree when done"
grep -q 'If `agent-max-sessions` prints more than 1' "$C"; ok $? "CLAUDE.md: the worktree rule is only for several-session people"
jq -e '.hooks.PreToolUse[0].matcher | test("MultiEdit")' "$R/etc/claude-code/managed-settings.json" >/dev/null; ok $? "guard sees MultiEdit"
jq -e '.hooks.PreToolUse[0].matcher | test("Edit") and test("Write") and test("NotebookEdit")' \
  "$R/etc/claude-code/managed-settings.json" >/dev/null; ok $? "guard sees Edit/Write/NotebookEdit"

echo "== PR review runner"
# every tracked file under the runner's bins, libs, share tree, unit and env is named in the installer, with the right mode
for f in claude-review-runner review-exec request-review add-review-user.sh set-review-token.sh; do
  grep -qE "(^|[ ])$f([ ;]|\$)" "$I"; ok $? "install-box.sh installs bin $f"
  [ -x "$R/usr/local/bin/$f" ]; ok $? "bin $f is executable in the bundle"
done
grep -E 'claude-review-runner( |;)' "$I" | grep -q 'put 755'; ok $? "review bins installed mode 755"
for f in review_queue review_github review_prepare review_session review_result review_approve review_runner review_config llm_alias_proxy; do
  grep -qxF "put 644 usr/local/lib/claude-agent/$f.py" "$I"; ok $? "install-box.sh installs $f.py mode 644"
  [ -f "$R/usr/local/lib/claude-agent/$f.py" ]; ok $? "$f.py exists"
done
for f in README.md UNATTENDED.md result.schema.json; do
  grep -qxF "put 644 usr/local/share/claude-agent/review/$f" "$I"; ok $? "install-box.sh installs review/$f mode 644"
done
SK=usr/local/share/claude-agent/review/skill/voicelog-pr-review
for f in $(cd "$R" && find "$SK" -type f | sort); do
  case "$f" in */scripts/*) m=755 ;; *) m=644 ;; esac
  grep -qxF "put $m $f" "$I"; ok $? "install-box.sh installs $f mode $m"
done
HN=usr/local/share/claude-agent/review/harness
for f in $(cd "$R" && find "$HN" -type f | sort); do
  case "$f" in *.sh) m=755 ;; *) m=644 ;; esac
  grep -qxF "put $m $f" "$I"; ok $? "install-box.sh installs $f mode $m"
done
grep -q 'claude-review-runner.service' "$I" && grep -E 'claude-review-runner.service' "$I" | grep -qv 'enable'; ok $? "install-box.sh installs the runner unit"
! grep -E 'systemctl (enable|start|restart).*claude-review-runner' "$I" | grep -qv '^ *#\|echo'; ok $? "install-box.sh never enables or starts the runner"
grep -E 'review-runner\.env' "$I" | grep -q '\[ ! -f /etc/claude-code/review-runner.env \]'; ok $? "review-runner.env is installed only when missing"
grep -qE 'install -d -m 711 /var/lib/claude-review' "$I"; ok $? "install-box.sh creates /var/lib/claude-review (711)"
grep -q 'Not started.*claude-review-runner' "$I" && grep -q 'add-review-user.sh' "$I" && grep -q 'enable --now claude-review-runner' "$I"; ok $? "the Not started note names the runner steps"
grep -q 'request-review dhrutiman' "$C" && grep -q 'Agents never approve PRs' "$C"; ok $? "CLAUDE.md: request-review and the never-approve rule"
grep -q 'later task' "$R/usr/local/share/claude-agent/review/UNATTENDED.md"; [ $? != 0 ]; ok $? "UNATTENDED.md has no build-process wording"

printf '\n%d passed, %d failed\n' "$pass" "$fail"
[ "$fail" = 0 ]
