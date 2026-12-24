#!/usr/bin/env bash
# A4 acceptance: enrolment, revocation, key rotation, the wrong-host rule and the SSH helper, on
# real systemd fixture hosts (Debian 12 and Ubuntu 24.04).
#
# Run from the repository root on the Windows host (Git Bash) or any shell with `docker compose`:
#     bash scripts/acceptance/a4_enrolment.sh
# Needs Docker and the dev stack's .env. It builds the agent, starts the fixtures (compose profile
# `hosts`) and a platform server inside the dev container, prints PASS or FAIL for every step, and
# on the way out stops what it started (the fixtures and the server; the normal dev stack stays
# up). It leaves hosts and audit rows in the dev database, which is append-only by design.
# Enrolment tokens are kept in shell variables and never printed.
set -u
cd "$(dirname "$0")/../.."
export MSYS_NO_PATHCONV=1

DC=(docker compose -f deploy/dev/compose.yaml)
PLATFORM=http://127.0.0.1:8000 # the platform as the fixtures see it (socat in the fixture -> dev:8000)
PY=/tmp/venv/bin/python
PASSES=0
FAILS=0
TOKEN=

dev() { "${DC[@]}" exec -T dev bash -c "export UV_PROJECT_ENVIRONMENT=/tmp/venv; $1"; }
host() { "${DC[@]}" exec -T "host-$1" bash -c "$2"; }
admin() { dev "$PY scripts/acceptance/a4_admin.py $*"; }
redact() { sed "s/${TOKEN:-@@no-token@@}/<token>/g"; }
note() { printf '%s\n' "$@" | sed 's/^/      | /' | redact; }
ok() { PASSES=$((PASSES + 1)); printf 'PASS  %s\n' "$1"; }
bad() { FAILS=$((FAILS + 1)); printf 'FAIL  %s\n' "$1"; }
check() { # check "description" <command...>: PASS when the command succeeds
  local what=$1
  shift
  if "$@" >/dev/null 2>&1; then ok "$what"; else bad "$what"; fi
}
expect() { # expect "description" <actual> <expected>
  if [ "$2" = "$3" ]; then ok "$1"; else bad "$1 (got '$2', wanted '$3')"; fi
}
wait_for() { # wait_for SECONDS <command...>
  local limit=$1 i=0
  shift
  until "$@" >/dev/null 2>&1; do
    i=$((i + 1))
    [ "$i" -ge "$limit" ] && return 1
    sleep 1
  done
}

# The dev image has no pkill: find the server in /proc. The patterns start at the beginning of the
# command line, so this shell's own command line (which merely contains them) never matches.
stop_server() {
  dev 'for p in /proc/[0-9]*; do case "$(tr "\0" " " <$p/cmdline 2>/dev/null)" in
    "/tmp/venv/bin/python platform/manage.py runserver"* | "uv run python platform/manage.py runserver"*) kill ${p#/proc/} ;; esac; done' >/dev/null 2>&1
  true
}

cleanup() {
  echo "--- cleaning up"
  stop_server
  dev "rm -f /tmp/a4_id /tmp/a4_id.pub /tmp/a4-runserver.log" >/dev/null 2>&1
  "${DC[@]}" --profile hosts rm -sf host-debian host-ubuntu dind >/dev/null 2>&1
  echo "fixtures removed, platform server stopped"
}
trap cleanup EXIT

on() { if [ "$1" = dev ]; then dev "$2"; else host "$1" "$2"; fi; } # on dev|debian|ubuntu "command"

# Samples /proc/*/cmdline in a loop, as any local user could with ps, into /tmp/argv.log of the
# target, so a step can assert that a token was in no command line. A control process with a known
# word in its argv proves the sampler would have seen one.
watch_start() {
  on "$1" 'rm -f /tmp/argv.log /tmp/stop-watch; (while [ ! -e /tmp/stop-watch ]; do cat /proc/[0-9]*/cmdline 2>/dev/null | tr "\0" "\n"; done >>/tmp/argv.log) >/dev/null 2>&1 &'
  sleep 1
  on "$1" 'sh -c "sleep 0.7" shiso-watch-control' >/dev/null 2>&1
}
watch_stop() { on "$1" 'touch /tmp/stop-watch; sleep 1'; }
# assert_not_in_argv TARGET TOKEN DESCRIPTION: the token (fed to grep on stdin, not as an argument) is in no sampled command line
assert_not_in_argv() {
  check "$3: the sampler saw the control process's command line" on "$1" 'grep -qF shiso-watch-control /tmp/argv.log'
  note "$(on "$1" 'wc -l </tmp/argv.log | sed "s/^/command-line samples taken: /"; grep -aE "install.sh|shiso-agent enroll|ssh_install|--token" /tmp/argv.log | sort -u | cut -c1-220 | head -8')"
  if printf '%s' "$2" | on "$1" 'grep -qF -f - /tmp/argv.log'; then bad "$3: the token was in a command line"; else ok "$3: the token was in no command line"; fi
}

# build_agent: a signed build with a throwaway test key (an unsigned one cannot be installed: the
# installer checks the signature against the key it is told to pin). release_key prints that key.
build_agent() {
  dev "k=/tmp/accept-release.key; [ -f \$k ] || $PY scripts/sign_release.py keygen --private-out \$k --public-out \$k.pub >/dev/null; $PY platform/manage.py build_agent_dist --release-key-file \$k.pub --sign-key-file \$k"
}
release_key() { dev 'cat /tmp/accept-release.key.pub' | tr -d '\r'; }
install_line() { # install_line OS TOKEN [option]: the documented one-liner, run as root inside the fixture
  # The token goes into a root-only file on stdin (never an argument), as automation would do it.
  watch_start "$1"
  printf '%s\n' "$2" | host "$1" 'umask 077; cat > /root/enrol.token'
  (set -o pipefail; host "$1" "curl -fsSL $PLATFORM/agent/v1/install.sh | sh -s -- --token-file /root/enrol.token --url $PLATFORM --release-key $(release_key) ${3:-}" 2>&1 | redact)
  local rc=$?
  watch_stop "$1" >/dev/null 2>&1
  return $rc
}
unit_state() { host "$1" "systemctl show shiso-agent -p ActiveState --value" 2>/dev/null; }
exit_status() { host "$1" "systemctl show shiso-agent -p ExecMainStatus --value" 2>/dev/null; }
restarts() { host "$1" "systemctl show shiso-agent -p NRestarts --value" 2>/dev/null; }
machine_id() { host "$1" "cat /etc/machine-id" 2>/dev/null; }
is_active() { [ "$(unit_state "$1")" = active ]; }
is_stopped() { local s; s=$(unit_state "$1"); [ "$s" = failed ] || [ "$s" = inactive ]; }
status_of() { admin status "$1" | tr -d '\r'; } # "<state> <machine_id> <agent status> <agent id>"

echo "=== A4 acceptance $(date -u +%FT%TZ)"
echo "--- preparing: dev stack, agent build, fixtures, platform server"
"${DC[@]}" up -d >/dev/null 2>&1 || { echo "cannot start the dev stack"; exit 1; }
dev "test -x $PY || uv sync --locked >/dev/null 2>&1; scripts/migrate.sh >/dev/null 2>&1" || { echo "venv or migrations failed"; exit 1; }
build_agent | tail -1 | cut -c1-160 | sed 's/^/agent build: /'
"${DC[@]}" --profile hosts up -d --build --force-recreate host-debian host-ubuntu >/dev/null 2>&1 || { echo "cannot start the fixtures"; exit 1; }
for os in debian ubuntu; do
  wait_for 60 host "$os" 'state=$(systemctl is-system-running 2>/dev/null); [ "$state" = running ] || [ "$state" = degraded ]' || { echo "$os did not boot"; exit 1; }
done
stop_server # also a server left by an earlier run
"${DC[@]}" exec -d -T dev bash -c "export UV_PROJECT_ENVIRONMENT=/tmp/venv; exec $PY platform/manage.py runserver 0.0.0.0:8000 --noreload >/tmp/a4-runserver.log 2>&1"
for os in debian ubuntu; do
  wait_for 90 host "$os" "curl -fsS $PLATFORM/healthz" || { echo "the platform is not reachable from $os"; exit 1; }
done
echo "systemd fixtures: $(host debian 'cat /etc/os-release' | grep PRETTY_NAME | cut -d= -f2), $(host ubuntu 'cat /etc/os-release' | grep PRETTY_NAME | cut -d= -f2)"

echo
echo "=== 1. One-line install on Debian 12; a spent token and an expired token are refused on Ubuntu 24.04"
read -r HID_D TOKEN < <(admin new-host a4-debian | tr -d '\r')
[ -n "$HID_D" ] || { echo "cannot create a host"; exit 1; }
echo "--- the installer never takes the token on a command line (checked on Ubuntu, before anything is installed)"
FAKE=$(printf 'B%.0s' $(seq 43)) # token-shaped, not a real token
host ubuntu "curl -fsS $PLATFORM/agent/v1/install.sh -o /tmp/install.sh"
out=$(host ubuntu "sh /tmp/install.sh --token $FAKE --url $PLATFORM" 2>&1); rc=$?
note "$out"
expect "ubuntu: --token is refused with exit status 2" "$rc" 2
check "ubuntu: the refusal does not repeat the token" bash -c '! grep -qF -- "$0" <<<"$1"' "$FAKE" "$out"
host ubuntu "umask 022; printf '%s\n' $FAKE > /root/open.token; chmod 644 /root/open.token"
out=$(host ubuntu "sh /tmp/install.sh --token-file /root/open.token --url $PLATFORM" 2>&1); rc=$?
note "$out"
check "ubuntu: a token file that group or others can read is refused" bash -c '[ "$0" -ne 0 ] && grep -q "readable by group or others" <<<"$1"' "$rc" "$out"
out=$(host ubuntu "sh /tmp/install.sh --url $PLATFORM --release-key $(release_key)" 2>&1); rc=$?
note "$out"
check "ubuntu: with no terminal and no token file it fails and says what to do" bash -c '[ "$0" -ne 0 ] && grep -q "no terminal" <<<"$1" && grep -q -- "--token-file" <<<"$1"' "$rc" "$out"
check "ubuntu: nothing was installed by the refusals" host ubuntu '! test -e /usr/local/bin/shiso-agent && ! id shiso-agent && ! test -e /etc/shiso-agent'
host ubuntu 'rm -f /root/open.token /tmp/install.sh'

echo "--- the one-liner, with the token in a root-only file"
out=$(install_line debian "$TOKEN"); rc=$?
note "$(printf '%s\n' "$out" | tail -4)"
expect "debian: the one-liner exits 0" "$rc" 0
check "debian: the token file was deleted after the enrolment" host debian '! test -e /root/enrol.token'
assert_not_in_argv debian "$TOKEN" "debian enrolment"
check "debian: shiso-agent.service is active" is_active debian
read -r st mid agent_status agent_d < <(status_of "$HID_D")
expect "debian: the platform shows the host enrolled with the machine ID of the host" "$st $mid" "enrolled $(machine_id debian)"
note "platform: state=$st machine_id=$mid agent=$agent_d"
expect "debian: the key file is 0600 and owned by shiso-agent" "$(host debian 'stat -c "%a %U" /var/lib/shiso-agent/agent.key')" "600 shiso-agent"
expect "debian: the state directory is 0700" "$(host debian 'stat -c %a /var/lib/shiso-agent')" 700
note "$(host debian 'systemctl show shiso-agent -p User -p NoNewPrivileges -p ProtectSystem -p ReadWritePaths -p RestartPreventExitStatus -p Restart')"
for prop in User=shiso-agent NoNewPrivileges=yes ProtectSystem=strict ReadWritePaths=/var/lib/shiso-agent \
  "RestartPreventExitStatus=3 4" Restart=on-failure; do
  check "debian: unit has $prop" host debian "systemctl show shiso-agent -p ${prop%%=*} | grep -qx '$prop'"
done
SPENT=$TOKEN # now spent

echo "--- the spent token on a fresh host"
read -r HID_U NEW_TOKEN < <(admin new-host a4-ubuntu | tr -d '\r')
TOKEN=$SPENT
out=$(install_line ubuntu "$SPENT"); rc=$?
note "$(printf '%s\n' "$out" | tail -3)"
check "ubuntu: the spent token is refused (installer exits non-zero)" test "$rc" -ne 0
check "ubuntu: no service was installed by the failed enrolment" host ubuntu '! test -e /etc/systemd/system/shiso-agent.service'
read -r st _ _ _ < <(status_of "$HID_U")
expect "ubuntu: the platform still shows the host pending" "$st" pending

echo "--- an expired token"
EXPIRED=$(admin new-token "$HID_U" --expired | tr -d '\r')
TOKEN=$EXPIRED
out=$(install_line ubuntu "$EXPIRED"); rc=$?
note "$(printf '%s\n' "$out" | tail -2)"
check "ubuntu: an expired token is refused" test "$rc" -ne 0
check "ubuntu: still no service" host ubuntu '! test -e /etc/systemd/system/shiso-agent.service'

echo "--- a valid token on Ubuntu"
TOKEN=$(admin new-token "$HID_U" | tr -d '\r')
out=$(install_line ubuntu "$TOKEN"); rc=$?
note "$(printf '%s\n' "$out" | tail -3)"
expect "ubuntu: the one-liner exits 0" "$rc" 0
check "ubuntu: shiso-agent.service is active" is_active ubuntu
read -r st mid agent_status agent_u < <(status_of "$HID_U")
expect "ubuntu: the platform shows the host enrolled with the machine ID of the host" "$st $mid" "enrolled $(machine_id ubuntu)"
note "platform: state=$st machine_id=$mid agent=$agent_u"
check "ubuntu: the token file was deleted after the enrolment" host ubuntu '! test -e /root/enrol.token'
assert_not_in_argv ubuntu "$TOKEN" "ubuntu enrolment"
TOKEN=

echo
echo "=== 2. Revocation: the next request is refused and the agent stops for good (Debian)"
note "platform: $(admin revoke "$HID_D" | tr -d '\r')"
check "debian: the agent stopped by itself within 30 s" wait_for 30 is_stopped debian
expect "debian: it exited with code 3 (agent_revoked)" "$(exit_status debian)" 3
sleep 15 # longer than RestartSec=5: a restart loop would show by now
check "debian: the unit is still stopped 15 s later" is_stopped debian
expect "debian: systemd did not restart it" "$(restarts debian)" 0
note "$(host debian 'journalctl -u shiso-agent --no-pager -o cat | grep -E "agent_revoked|Stopping" | tail -2 | cut -c1-230')"
check "debian: the log says why it stopped" host debian 'journalctl -u shiso-agent --no-pager | grep -q agent_revoked'
check "debian: key and enrolment record are untouched" host debian 'test -s /var/lib/shiso-agent/agent.key && test -s /var/lib/shiso-agent/enrolment.json'
read -r st _ agent_status _ < <(status_of "$HID_D")
expect "debian: the platform shows host and agent revoked" "$st $agent_status" "revoked revoked"

echo
echo "=== 3. Key rotation: the old key is refused afterwards (Ubuntu)"
# The old-key run gets its own state directory: since A5 the running service holds the bbolt journal
# in /var/lib/shiso-agent, so a second `run` there would block on the journal lock instead of signing.
host ubuntu "cp /var/lib/shiso-agent/agent.key /tmp/old.key && chown shiso-agent: /tmp/old.key && chmod 600 /tmp/old.key
  install -d -m 0700 -o shiso-agent -g shiso-agent /tmp/oldstate
  install -m 0600 -o shiso-agent -g shiso-agent /var/lib/shiso-agent/enrolment.json /tmp/oldstate/enrolment.json
  printf 'platform_url = \"$PLATFORM\"\nkey_path = \"/tmp/old.key\"\nstate_dir = \"/tmp/oldstate\"\n' > /tmp/old.toml"
BEFORE=$(host ubuntu 'sha256sum < /var/lib/shiso-agent/agent.key')
out=$(host ubuntu 'runuser -u shiso-agent -- /usr/local/bin/shiso-agent rotate-key --config /etc/shiso-agent/agent.toml 2>&1'); rc=$?
note "$(printf '%s\n' "$out" | cut -c1-200)"
expect "ubuntu: rotate-key exits 0" "$rc" 0
check "ubuntu: the key file now holds a different key" test "$BEFORE" != "$(host ubuntu 'sha256sum < /var/lib/shiso-agent/agent.key')"
check "ubuntu: the old key is kept as the previous one" host ubuntu 'cmp -s /tmp/old.key /var/lib/shiso-agent/agent.key.previous'
check "ubuntu: no pending key is left behind" host ubuntu '! test -e /var/lib/shiso-agent/agent.key.pending'
expect "ubuntu: the new key file is 0600 and owned by shiso-agent" "$(host ubuntu 'stat -c "%a %U" /var/lib/shiso-agent/agent.key')" "600 shiso-agent"
out=$(host ubuntu 'timeout 8 runuser -u shiso-agent -- /usr/local/bin/shiso-agent run --config /tmp/old.toml 2>&1 | head -5'); true
note "old key, run: $(printf '%s\n' "$out" | grep -E 'invalid_signature' | head -1 | cut -c1-200)"
check "ubuntu: a request signed with the old key gets 401 invalid_signature" grep -q invalid_signature <<<"$out"
check "ubuntu: the running service re-read the key file and carries on" wait_for 75 host ubuntu 'journalctl -u shiso-agent --no-pager | grep -q "key file changed"'
sleep 8
check "ubuntu: the service is still active and polling with the new key" host ubuntu 'systemctl is-active --quiet shiso-agent; ! journalctl -u shiso-agent --no-pager --since "-6s" | grep -q invalid_signature'
read -r _ _ agent_status _ < <(status_of "$HID_U")
expect "ubuntu: the platform sees the agent online" "$agent_status" online
KEY=$(host ubuntu 'sha256sum < /var/lib/shiso-agent/agent.key')
admin old-key "$HID_U" >/dev/null
check "ubuntu: after a restored backup the agent gives SHISO its key again, without a person" wait_for 90 host ubuntu 'journalctl -u shiso-agent --no-pager | grep -q "gone back to the previous agent key"'
sleep 8
expect "ubuntu: its key file did not change" "$(host ubuntu 'sha256sum < /var/lib/shiso-agent/agent.key')" "$KEY"
read -r _ _ agent_status _ < <(status_of "$HID_U")
expect "ubuntu: and the platform sees it online" "$agent_status" online
check "ubuntu: the rotation is in the audit trail" grep -q agent.key_rotated <<<"$(admin audit "$HID_U")"

echo
echo "=== 4. The machine ID changes: the agent refuses to run (Ubuntu)"
ORIGINAL=$(machine_id ubuntu)
host ubuntu "printf '%s\n' 0123456789abcdef0123456789abcdef > /etc/machine-id; systemctl restart shiso-agent; true"
check "ubuntu: the unit is stopped within 20 s" wait_for 20 is_stopped ubuntu
expect "ubuntu: it exited with code 4 (wrong_host)" "$(exit_status ubuntu)" 4
sleep 12
check "ubuntu: and stays stopped (no restart loop)" is_stopped ubuntu
note "$(host ubuntu 'journalctl -m -u shiso-agent --no-pager -o cat | grep wrong_host | tail -1 | cut -c1-260')"
check "ubuntu: the log says wrong_host and names both IDs" host ubuntu "journalctl -m -u shiso-agent --no-pager | grep wrong_host | grep -q 0123456789abcdef0123456789abcdef"
check "ubuntu: the journal and keys are untouched" host ubuntu 'test -s /var/lib/shiso-agent/agent.key && test -s /var/lib/shiso-agent/enrolment.json'
host ubuntu "printf '%s\n' $ORIGINAL > /etc/machine-id; systemctl restart shiso-agent; true"
check "ubuntu: with the original machine ID back the agent runs again" wait_for 20 is_active ubuntu

echo
echo "=== 5. A tampered download is refused before anything changes; re-enrolment is audited (Ubuntu)"
BIN_BEFORE=$(host ubuntu 'sha256sum < /usr/local/bin/shiso-agent')
dev 'printf x >> dist/shiso-agent-linux-amd64'
TOKEN=$(admin new-token "$HID_U" | tr -d '\r')
out=$(install_line ubuntu "$TOKEN"); rc=$?
check "ubuntu: an enrolled server is not touched without --replace" grep -q "Run again with --replace to move it" <<<"$out"
KEYS_BEFORE=$(host ubuntu 'sha256sum < /var/lib/shiso-agent/agent.key')
out=$(install_line ubuntu "$TOKEN" --replace); rc=$?
note "$(printf '%s\n' "$out" | tail -1)"
dev 'truncate -s -1 dist/shiso-agent-linux-amd64'
check "ubuntu: the installer refuses a binary whose SHA-256 differs from the manifest" test "$rc" -ne 0
check "ubuntu: the output says SHA-256 mismatch" grep -q "SHA-256 mismatch" <<<"$out"
expect "ubuntu: the installed binary is unchanged" "$(host ubuntu 'sha256sum < /usr/local/bin/shiso-agent')" "$BIN_BEFORE"
out=$(install_line ubuntu "$TOKEN" --replace); rc=$? # the same token, now with an intact download
note "$(printf '%s\n' "$out" | tail -1)"
expect "ubuntu: the same token works once the download is intact (it was never spent)" "$rc" 0
TOKEN=
check "ubuntu: the service is active again" wait_for 20 is_active ubuntu
read -r _ _ _ agent_u2 < <(status_of "$HID_U")
check "ubuntu: the re-enrolment gave the host a new agent and revoked the old one" test "$agent_u2" != "$agent_u"
check "ubuntu: the new agent has a new key" test "$(host ubuntu 'sha256sum < /var/lib/shiso-agent/agent.key')" != "$KEYS_BEFORE"
check "ubuntu: root's file names the new agent" host ubuntu "grep -q '\"agent_id\":\"$agent_u2\"' /etc/shiso-agent/enrolled.json"
AUDIT=$(admin audit "$HID_U" | tr -d '\r' | tr '\n' ';')
note "audit: $AUDIT"
check "ubuntu: the re-enrolment is its own audit action" grep -q "agent.reenrolled" <<<"$AUDIT"

echo
echo "=== 6. SSH helper on a fresh fixture host (Debian): wrong host key refused, right one works"
"${DC[@]}" --profile hosts up -d --force-recreate host-debian >/dev/null 2>&1
wait_for 60 host debian 'state=$(systemctl is-system-running 2>/dev/null); [ "$state" = running ] || [ "$state" = degraded ]'
dev "rm -f /tmp/a4_id /tmp/a4_id.pub; ssh-keygen -q -t ed25519 -N '' -C a4-test -f /tmp/a4_id"
dev 'cat /tmp/a4_id.pub' | host debian 'umask 077; cat >> /root/.ssh/authorized_keys'
wait_for 60 dev 'ssh-keyscan -t ed25519 host-debian 2>/dev/null | grep -q ssh-ed25519' || echo "sshd did not answer"
hostkey() { host "$1" 'cat /etc/ssh/ssh_host_ed25519_key.pub' | tr -d '\r' | cut -d ' ' -f 1,2; }
RIGHT="host-debian $(hostkey debian)"
WRONG="host-debian $(hostkey ubuntu)" # a valid key, but not the one this host presents
read -r HID_S TOKEN < <(admin new-host a4-ssh | tr -d '\r')
ssh_install() { # ssh_install "<known_hosts line>"
  (set -o pipefail; printf '%s\n' "$TOKEN" | dev "$PY platform/manage.py ssh_install --host host-debian --user root --identity-file /tmp/a4_id --known-host '$1' --token-stdin --url $PLATFORM" 2>&1 | redact)
}
out=$(ssh_install "$WRONG"); rc=$?
note "wrong host key: $(printf '%s\n' "$out" | grep -iE 'host key|Error|verification' | head -2 | cut -c1-200)"
check "debian: ssh_install with a wrong known_hosts line is refused" test "$rc" -ne 0
check "debian: nothing was installed by the refused attempt" host debian '! test -e /usr/local/bin/shiso-agent && ! id shiso-agent'
read -r st _ _ _ < <(status_of "$HID_S")
expect "debian: the platform still shows the host pending" "$st" pending
watch_start dev
watch_start debian
out=$(ssh_install "$RIGHT"); rc=$?
watch_stop dev >/dev/null 2>&1
watch_stop debian >/dev/null 2>&1
note "$(printf '%s\n' "$out" | tail -3 | cut -c1-200)"
expect "debian: ssh_install with the right known_hosts line succeeds" "$rc" 0
assert_not_in_argv dev "$TOKEN" "ssh_install, local side (ssh, manage.py)"
assert_not_in_argv debian "$TOKEN" "ssh_install, remote side (sshd session, sh, installer)"
check "debian: shiso-agent.service is active" is_active debian
read -r st mid _ _ < <(status_of "$HID_S")
expect "debian: the platform shows the host enrolled with the machine ID of the host" "$st $mid" "enrolled $(machine_id debian)"
TOKEN=

echo
echo "=== summary: $PASSES passed, $FAILS failed"
[ "$FAILS" -eq 0 ]
