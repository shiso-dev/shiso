#!/usr/bin/env bash
# M04 exit gate, the part that needs systemd: install, revoke with the real unit, wrong host with
# the real unit, the helper, a platform outage with an Odoo unit that must stay up, and a failed
# agent upgrade that must keep the operation history. The rest of the gate runs without systemd in
# `pytest -m agent_gate` (platform/tests/test_m04_gate.py); docs/evidence/M04.md maps every item.
#
# Run from the repository root on the Windows host (Git Bash) or any shell with `docker compose`:
#     bash scripts/acceptance/m04_gate.sh
# To keep clear of another checkout's stack: SHISO_COMPOSE_PROJECT=shiso-m04 bash scripts/...
# It builds the agent, starts the fixtures (compose profile `hosts`) and the platform (web server,
# Temporal worker, dispatcher) in the dev container, prints PASS or FAIL per step and stops what it
# started. The failed-upgrade part runs scripts/acceptance/a7_update.sh sections 3 and 5c (its own
# fixtures, its own throw-away keys) after this script has cleaned up. Tokens are never printed.
set -u
cd "$(dirname "$0")/../.."
export MSYS_NO_PATHCONV=1

DC=(docker compose ${SHISO_COMPOSE_PROJECT:+-p "$SHISO_COMPOSE_PROJECT"} -f deploy/dev/compose.yaml)
PLATFORM=http://127.0.0.1:8000 # the platform as the fixtures see it (socat in the fixture -> dev:8000)
PY=/tmp/venv/bin/python
DEB=/var/lib/shiso-agent
# shellcheck source=scripts/acceptance/lib.sh
. scripts/acceptance/lib.sh

cleanup() {
  echo "--- cleaning up"
  stop_platform
  dev "rm -f /tmp/m04-*.log" >/dev/null 2>&1
  "${DC[@]}" --profile hosts rm -sf host-debian host-ubuntu dind >/dev/null 2>&1
  echo "fixtures removed, platform processes stopped"
}
trap cleanup EXIT

unit() { host "$1" "systemctl show shiso-agent -p $2 --value" | tr -d '\r'; }
odoo() { host "$1" "systemctl show odoo-fixture -p $2 --value" | tr -d '\r'; }
journal_dump() { host "$1" "cp $DEB/journal.db /tmp/j.copy && shiso-agent journal-dump /tmp/j.copy; rm -f /tmp/j.copy" | tr -d '\r'; }
task_state() { admin task "$1" | cut -d' ' -f1; }
task_done() { [ "$(task_state "$1")" = succeeded ]; }
journal_has() { journal_dump "$1" | grep -q "$2"; } # journal_has OS PATTERN
agent_runs() { host "$1" "wc -l < $DEB/markers/$2.runs 2>/dev/null || echo 0" | tr -d '\r '; }
unit_is() { [ "$(unit "$1" ActiveState)" = "$2" ]; } # unit_is OS STATE

echo "=== M04 gate (systemd fixtures) $(date -u +%FT%TZ)"
echo "--- preparing: dev stack, agent build, fixtures, platform (web, worker, dispatcher)"
"${DC[@]}" up -d >/dev/null 2>&1 || { echo "cannot start the dev stack"; exit 1; }
dev "test -x $PY || uv sync --locked >/dev/null 2>&1; scripts/migrate.sh >/dev/null 2>&1" || { echo "venv or migrations failed"; exit 1; }
build_agent | tail -1 | cut -c1-150 | sed 's/^/agent build: /'
"${DC[@]}" --profile hosts up -d --build --force-recreate dind host-debian host-ubuntu >/dev/null 2>&1 || { echo "cannot start the fixtures"; exit 1; }
for os in debian ubuntu; do
  wait_for 60 host "$os" 'state=$(systemctl is-system-running 2>/dev/null); [ "$state" = running ] || [ "$state" = degraded ]' || { echo "$os did not boot"; exit 1; }
done
stop_platform
start_platform
for os in debian ubuntu; do
  wait_for 90 host "$os" "curl -fsS $PLATFORM/healthz" || { echo "the platform is not reachable from $os"; exit 1; }
done
expect "the platform is three processes: web server, worker, dispatcher" "$(platform_processes)" 3

echo
echo "=== 1. Install by the one-liner; the Odoo fixture unit is running"
read -r HID_D TOKEN < <(admin new-host m04-debian)
out=$(install_line debian "$TOKEN"); rc=$?
note "$(printf '%s\n' "$out" | tail -2)"
expect "debian: install.sh exits 0" "$rc" 0
TOKEN=
read -r HID_U TOKEN < <(admin new-host m04-ubuntu)
out=$(install_line ubuntu "$TOKEN"); rc=$?
expect "ubuntu: install.sh exits 0" "$rc" 0
TOKEN=
for os in debian ubuntu; do
  expect "$os: shiso-agent.service is active" "$(unit "$os" ActiveState)" active
  expect "$os: the agent runs as shiso-agent" "$(host "$os" "ps -o user= -p $(unit "$os" MainPID)" | tr -d '\r ')" shiso-agent
  expect "$os: odoo-fixture.service (the stand-in for Odoo) is active" "$(odoo "$os" ActiveState)" active
  hid=$([ "$os" = debian ] && echo "$HID_D" || echo "$HID_U")
  T=$(admin issue "$hid" host.facts)
  wait_for 90 task_done "$T"
  expect "$os: control: a task runs end to end (host.facts)" "$(admin task "$T" | cut -d' ' -f1-2)" "succeeded succeeded"
done

echo
echo "=== 2. The privileged read helper (Debian)"
out=$(host debian 'runuser -u shiso-agent -- shiso-agent helper-status' | tr -d '\r')
check "debian: the agent reaches the root helper" bash -c '[[ $1 == "helper reachable: version "* ]]' _ "$out"
r=$(printf '%s' '{"type":"file.read","path":"/etc/odoo/odoo.conf"}' | host debian 'runuser -u shiso-agent -- socat -t5 - UNIX-CONNECT:/run/shiso-agent-helper/helper.sock')
check "debian: the helper reads the 0640 Odoo config for the agent user" bash -c '[[ $1 == *"\"ok\":true"* && $1 == *"\"data\":"* ]]' _ "$r"
r=$(printf '%s' '{"type":"file.read","path":"/etc/odoo/odoo.conf"}' | host debian 'socat -t5 - UNIX-CONNECT:/run/shiso-agent-helper/helper.sock')
check "debian: and refuses any other caller, root included (forbidden_peer, no data)" bash -c '[[ $1 == *forbidden_peer* && $1 != *"\"data\""* ]]' _ "$r"
r=$(printf '%s' '{"type":"file.read","path":"/etc/shadow"}' | host debian 'runuser -u shiso-agent -- socat -t5 - UNIX-CONNECT:/run/shiso-agent-helper/helper.sock')
check "debian: and a path outside the allow-list (refused, no data)" bash -c '[[ $1 == *"\"ok\":false"* && $1 != *"\"data\""* ]]' _ "$r"

echo
echo "=== 3. Platform outage: web server, worker and dispatcher stopped; the agent and the Odoo unit keep running (Debian)"
AGENT_PID=$(unit debian MainPID); ODOO_PID=$(odoo debian MainPID); RESTARTS=$(unit debian NRestarts)
T_O=$(admin issue "$HID_D" noop.marker name=outage sleep_ms=15000)
wait_for 60 journal_has debian 'noop.marker.*started#'
JBEFORE=$(journal_dump debian)
stop_platform
expect "the three platform processes are gone" "$(platform_processes)" 0
sleep 30 # the effect (15 s) finishes with nobody to tell; the agent retries
expect "debian: during the outage the agent unit is still active, same process, never restarted" "$(unit debian ActiveState) $(unit debian MainPID) $(unit debian NRestarts)" "active $AGENT_PID $RESTARTS"
expect "debian: during the outage the Odoo fixture unit is active and is the same process" "$(odoo debian ActiveState) $(odoo debian MainPID)" "active $ODOO_PID"
check "debian: the agent logged its failed requests (it retries with backoff)" bash -c '[[ $1 == *"request failed"* || $1 == *"results not delivered"* ]]' _ "$(host debian 'journalctl -u shiso-agent -o cat --no-pager | tail -30')"
check "debian: the effect completed during the outage and the journal recorded it in order (accepted, started, succeeded)" bash -c '[[ $1 == *"noop.marker"*accepted#*started#*succeeded#* ]]' _ "$(journal_dump debian)"
expect "debian: every other journal entry is exactly as before the outage" "$(journal_dump debian | grep -v noop.marker)" "$(grep -v noop.marker <<<"$JBEFORE")"
expect "debian: the effect ran exactly once" "$(agent_runs debian outage)" 1
start_platform
wait_for 90 host debian "curl -fsS $PLATFORM/healthz" || bad "the platform did not come back"
wait_for 120 task_done "$T_O" || bad "the backlog was not reported after the outage"
expect "debian: after the platform is back the whole backlog is reported: the task is succeeded on the platform" "$(admin task "$T_O" | cut -d' ' -f1-2)" "succeeded succeeded"
expect "debian: still one run, same agent process, same Odoo process" "$(agent_runs debian outage) $(unit debian MainPID) $(odoo debian MainPID)" "1 $AGENT_PID $ODOO_PID"

echo
echo "=== 4. Wrong host: a moved state directory (Debian)"
host debian 'systemctl stop shiso-agent'
JBEFORE=$(journal_dump debian)
host debian "cp $DEB/enrolment.json /root/enrolment.json.orig && sed -i 's/\"machine_id\":\"[0-9a-f]*\"/\"machine_id\":\"ffffffffffffffffffffffffffffffff\"/' $DEB/enrolment.json"
check "debian: the enrolment record now names another machine" host debian "grep -q ffffffffffffffffffffffffffffffff $DEB/enrolment.json"
host debian 'systemctl start shiso-agent'
wait_for 40 unit_is debian failed
sleep 15
expect "debian: the agent refuses to run: unit failed with exit status 4 (wrong_host)" "$(unit debian ActiveState) $(unit debian ExecMainStatus)" "failed 4"
expect "debian: and systemd did not restart it (RestartPreventExitStatus=3 4)" "$(unit debian NRestarts)" 0
check "debian: the log says wrong_host" bash -c '[[ $1 == *wrong_host* ]]' _ "$(host debian 'journalctl -u shiso-agent -o cat --no-pager | tail -20')"
expect "debian: the journal is untouched" "$(journal_dump debian)" "$JBEFORE"
expect "debian: the Odoo unit is unaffected" "$(odoo debian ActiveState) $(odoo debian MainPID)" "active $ODOO_PID"
host debian "cp /root/enrolment.json.orig $DEB/enrolment.json && chown shiso-agent:shiso-agent $DEB/enrolment.json && chmod 600 $DEB/enrolment.json && systemctl reset-failed shiso-agent; systemctl start shiso-agent"
sleep 6
expect "debian: control: with the right identity restored the agent runs again" "$(unit debian ActiveState)" active

echo
echo "=== 5. Revoke during an active connection (Ubuntu): the declared safe stop"
O_PID=$(odoo ubuntu MainPID)
T_R=$(admin issue "$HID_U" noop.marker name=revoked sleep_ms=8000)
wait_for 60 journal_has ubuntu 'noop.marker.*started#'
expect "ubuntu: control: the agent was connected and working (the effect has begun)" "$(agent_runs ubuntu revoked)" 1
admin revoke "$HID_U" >/dev/null
wait_for 90 unit_is ubuntu failed
sleep 40
expect "ubuntu: the unit is failed with exit status 3 (agent_revoked)" "$(unit ubuntu ActiveState) $(unit ubuntu ExecMainStatus)" "failed 3"
expect "ubuntu: systemd did not restart it, even after 40 s" "$(unit ubuntu NRestarts)" 0
check "ubuntu: the log says why and that no further requests are made" bash -c '[[ $1 == *agent_revoked* && $1 == *"Stopping; no further requests"* ]]' _ "$(host ubuntu 'journalctl -u shiso-agent -o cat --no-pager | tail -20')"
check "ubuntu: the running effect finished inside the shutdown grace (its marker holds the task id)" host ubuntu "grep -q $T_R $DEB/markers/revoked"
check "ubuntu: and the journal kept it (succeeded)" journal_has ubuntu 'noop.marker.*succeeded#'
expect "ubuntu: the platform never accepted the revoked agent's result: the task is still 'started'" "$(task_state "$T_R")" started
expect "ubuntu: the platform refuses to issue a task for the revoked host (no task id comes back)" "$(admin issue "$HID_U" host.facts 2>/dev/null)" ""
expect "ubuntu: the Odoo unit is unaffected by the revocation" "$(odoo ubuntu ActiveState) $(odoo ubuntu MainPID)" "active $O_PID"

echo
echo "=== M04 gate (systemd fixtures): $PASSES passed, $FAILS failed"
FIXTURE_FAILS=$FAILS
cleanup

echo
echo "=== 6. A failed agent upgrade keeps the operation history (a7_update.sh sections 3 and 5c: signed update, then a release that migrated the journal and died)"
A7_OUT=$(A7_ONLY="3 5c" bash scripts/acceptance/a7_update.sh 2>&1)
printf '%s\n' "$A7_OUT" | grep -E "^(=== |FAIL)" | cut -c1-200
A7_LINE=$(printf '%s\n' "$A7_OUT" | grep -E "^=== A7:" | tail -1)
check "the upgrade success and the failed upgrade with rollback passed with no FAIL, journal and platform history identical" bash -c '[[ $1 == *" 0 failed" ]]' _ "$A7_LINE"

echo
echo "=== M04 gate script: $FIXTURE_FAILS failed in sections 1 to 5; ${A7_LINE:-no a7 result}"
[ "$FIXTURE_FAILS" -eq 0 ] && [[ "$A7_LINE" == *" 0 failed" ]]
