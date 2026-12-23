#!/usr/bin/env bash
# C2 acceptance, host-driven: the four discover.* observations, run end to end by the real agent and
# helper on the M03 fixtures (whichever mode build.sh built last), through a real platform
# (web server, worker, dispatcher) with the mutation protocol range narrowed so that only
# observations may reach the agents (the A7 rule).
#
#   bash deploy/dev/fixtures/m03/build.sh --stub        # or --real
#   bash scripts/acceptance/c2_discovery.sh
#
# Checks: version and edition of F3 and F4 from the image name (real mode: the owner's images), the
# facts of F1, F2, F5 and F6 against expected/<mode>, denied with its pattern, unsupported with the
# other probes answering, every output against its schema, and the planted secret (read from
# deploy/dev/fixtures/m03/.state/planted-secret, never printed) absent from every stored task output,
# the platform tables, the agent and helper journald logs and the raw bbolt journal, with a positive
# control for each search. It does not recreate the fixture hosts; it installs the agent on host-debian
# and host-ubuntu and removes it again. Run from the repository root in Git Bash.
set -u
cd "$(dirname "$0")/../.."
export MSYS_NO_PATHCONV=1
DC=(docker compose ${SHISO_COMPOSE_PROJECT:+-p "$SHISO_COMPOSE_PROJECT"} -f deploy/dev/compose.yaml)
PLATFORM=http://127.0.0.1:8000
PY=/tmp/venv/bin/python
FIX=deploy/dev/fixtures/m03
RANGE='export SHISO_AGENT_PROTOCOL_ACCEPTED=1-2 SHISO_AGENT_PROTOCOL_MUTATION=2-2 SHISO_TASK_QUEUE=acceptance-c2'  # own queue: the worker's schedule reconcile must not touch the dev stack's
# shellcheck source=scripts/acceptance/lib.sh
. scripts/acceptance/lib.sh
admin() { dev "$RANGE; $PY scripts/acceptance/a4_admin.py $*" | tr -d '\r'; }
nonzero() { if [ "${2:-0}" -ge 1 ] 2>/dev/null; then ok "$1"; else bad "$1 (got '$2')"; fi; }

[ -f "$FIX/.state/planted-secret" ] || { echo "no fixtures built: run $FIX/build.sh --stub or --real first"; exit 1; }
MODE=$(tr -d '\r\n' <"$FIX/.state/mode")
OUT=/tmp/c2-out
SECRETF=/workspaces/shiso/$FIX/.state/planted-secret

start_platform_c2() {
  local env="export UV_PROJECT_ENVIRONMENT=/tmp/venv; $RANGE; cd /workspaces/shiso"
  "${DC[@]}" exec -d -T dev bash -c "$env; exec $PY platform/manage.py runserver 0.0.0.0:8000 --noreload >/tmp/c2-runserver.log 2>&1"
  "${DC[@]}" exec -d -T dev bash -c "$env; SHISO_LEASE_SWEEP_SCHEDULE=0 SHISO_DISCOVERY_SCHEDULE=0 SHISO_PRUNE_SCHEDULES=0 SHISO_COMMAND_SCHEDULES=0 exec $PY platform/manage.py run_worker >/tmp/c2-worker.log 2>&1"
  "${DC[@]}" exec -d -T dev bash -c "$env; exec $PY platform/manage.py run_dispatcher >/tmp/c2-dispatcher.log 2>&1"
}

cleanup() {
  echo "--- cleaning up"
  stop_platform
  for os in debian ubuntu; do
    host $os 'systemctl disable --now shiso-agent.service shiso-agent-helper.service shiso-agent-update.path >/dev/null 2>&1
      rm -f /etc/systemd/system/shiso-agent*.service /etc/systemd/system/shiso-agent-update.path /usr/local/bin/shiso-agent /usr/local/bin/shiso-agent-helper /root/c2.secret /root/enrol.token
      rm -rf /var/lib/shiso-agent /var/lib/shiso-agent-update /etc/shiso-agent/agent.toml /run/shiso-agent-helper /tmp/c2-j.copy
      userdel shiso-agent 2>/dev/null; groupdel shiso-agent 2>/dev/null; systemctl daemon-reload' >/dev/null 2>&1
  done
  host debian 'rm -rf /srv/m03; [ -f /root/helper.toml.c2bak ] && mv /root/helper.toml.c2bak /etc/shiso-agent/helper.toml' >/dev/null 2>&1
  host ubuntu 'rm -f /etc/shiso-agent/helper.toml; rmdir /etc/shiso-agent 2>/dev/null' >/dev/null 2>&1
  [ -n "${C2_KEEP:-}" ] || dev "rm -rf $OUT /tmp/c2-*.log" >/dev/null 2>&1
  echo "agents removed, platform stopped; fixtures untouched"
}
trap cleanup EXIT

echo "=== C2 discovery on the $MODE fixtures $(date -u +%FT%TZ)"
echo "--- preparing: dev stack, fixture hosts and containers, agent build, platform"
"${DC[@]}" up -d >/dev/null 2>&1 || { echo "cannot start the dev stack"; exit 1; }
"${DC[@]}" --profile hosts up -d --no-recreate dind host-debian host-ubuntu >/dev/null 2>&1 || { echo "cannot start the fixture hosts"; exit 1; }
for os in debian ubuntu; do
  wait_for 60 host "$os" 'state=$(systemctl is-system-running 2>/dev/null); [ "$state" = running ] || [ "$state" = degraded ]' || { echo "$os did not boot"; exit 1; }
done
D() { "${DC[@]}" exec -T dind docker -H unix:///dind/docker.sock "$@"; }
D start shop-db-1 shop-odoo-1 erp18-db-1 erp18-odoo-1 erp19-odoo-1 >/dev/null 2>&1
host ubuntu 'pgrep -f /usr/local/bin/supervisord >/dev/null' || "${DC[@]}" exec -d -T host-ubuntu runuser -u deploy -- /usr/local/bin/supervisord
host debian 'systemctl start odoo18.service odoo19.service' >/dev/null 2>&1
host ubuntu 'systemctl start odoo-shop.service' >/dev/null 2>&1
dev "test -x $PY || uv sync --locked >/dev/null 2>&1; scripts/migrate.sh >/dev/null 2>&1" || { echo "venv or migrations failed"; exit 1; }
build_agent | tail -1 | cut -c1-150 | sed 's/^/agent build: /'
stop_platform
start_platform_c2
for os in debian ubuntu; do
  wait_for 90 host "$os" "curl -fsS $PLATFORM/healthz" || { echo "the platform is not reachable from $os"; exit 1; }
done
expect "the platform is three processes" "$(platform_processes)" 3
check "the debian helper.toml (default list plus custom paths) is the fixture's before the install" host debian 'grep -q "/opt/acme/\*.conf" /etc/shiso-agent/helper.toml'

echo
echo "=== 1. Install the agent on both fixture hosts"
declare -A HID
for os in debian ubuntu; do
  read -r HID[$os] TOKEN < <(admin new-host "c2-$os")
  out=$(install_line $os "$TOKEN"); rc=$?
  TOKEN=
  expect "$os: install.sh exits 0" "$rc" 0
  expect "$os: shiso-agent.service is active" "$(host $os 'systemctl show shiso-agent -p ActiveState --value' | tr -d '\r')" active
done
check "debian: the fixture's helper.toml survived the install" host debian 'grep -q "/opt/acme/\*.conf" /etc/shiso-agent/helper.toml'
host debian 'cp /etc/shiso-agent/helper.toml /root/helper.toml.c2bak'

echo
echo "=== 2. Run the four observations on each host"
dev "rm -rf $OUT; mkdir -p $OUT"
task_done() { [ "$(admin task "$1" | cut -d' ' -f1-2)" = "succeeded succeeded" ]; }
run_task() { # run_task OS TYPE [OUTNAME]
  local os=$1 type=$2 name=${3:-$1-${2#discover.}} T
  T=$(admin issue "${HID[$os]}" "$type")
  wait_for 120 task_done "$T"
  expect "$os: $type succeeded (generation 0, no lease, under the narrowed mutation range)" "$(admin task "$T" | cut -d' ' -f1-2)" "succeeded succeeded"
  dev "$RANGE; $PY scripts/acceptance/a4_admin.py output $T > $OUT/$name.json"
}
for os in debian ubuntu; do
  for t in systemd compose odoo_files edge; do run_task $os discover.$t; done
done
expect "a mutation is refused to these agents under the same range" "$(admin issue "${HID[debian]}" noop.marker name=x 2>/dev/null)" ""

echo
echo "=== 3. Make the Compose configurations readable by the helper (as an operator would) and read them again"
"${DC[@]}" exec -T dind tar -C /srv -c m03 | "${DC[@]}" exec -T -i host-debian tar -x -C /srv
host debian 'sed -i "s#^allow_paths = \[#allow_paths = [\"/srv/m03/*/odoo.conf\", #" /etc/shiso-agent/helper.toml; systemctl restart shiso-agent-helper.service'
wait_for 30 host debian 'runuser -u shiso-agent -- shiso-agent helper-status'
run_task debian discover.odoo_files debian-odoo_files-mirrored

echo
echo "=== 4. Facts, schemas, sizes"
res=$(dev "$PY scripts/acceptance/c2_check.py $OUT $MODE" | tr -d '\r')
printf '%s\n' "$res" | grep -v '^PASS' | grep -v '^FAIL' | head -5
while IFS= read -r line; do
  case $line in PASS*) ok "${line#PASS  }" ;; FAIL*) bad "${line#FAIL  }" ;; esac
done <<<"$res"

echo
echo "=== 5. The planted secret (never printed; counts only)"
for os in debian ubuntu; do host $os 'umask 077; cat > /root/c2.secret' <"$FIX/.state/planted-secret"; done
hits=$(dev "grep -rlF -f $SECRETF $OUT | wc -l")
expect "no stored task output file holds the secret ($(dev "ls $OUT | wc -l" | tr -d '\r') outputs)" "$(tr -d '\r ' <<<"$hits")" 0
scan=$(admin secret-scan "$SECRETF")
expect "no platform row holds it (tasks, results, audit, operations)" "$(tr '\n' ' ' <<<"$scan")" "AgentTask=0 AgentTaskResult=0 AuditEvent=0 Operation=0 "
nonzero "control: the secret is in F1's configuration on host-debian" "$(host debian 'grep -cF -f /root/c2.secret /opt/acme/odoo.conf' | tr -d '\r')"
expect "control: and in F2's unit file, so on the command line of odoo19.service" "$(host debian 'grep -cF -f /root/c2.secret /etc/systemd/system/odoo19.service' | tr -d '\r')" 1
expect "control: and in the environment of the F3 container" "$(D inspect shop-odoo-1 | grep -cF -f "$FIX/.state/planted-secret")" 1
nonzero "control: and in the F5 configuration on host-ubuntu" "$(host ubuntu 'grep -cF -f /root/c2.secret /opt/shop/odoo.conf' | tr -d '\r')"
for os in debian ubuntu; do
  nonzero "$os: control: the journal holds the outputs (the word probes is in the raw file)" "$(host $os 'cp /var/lib/shiso-agent/journal.db /tmp/c2-j.copy; grep -c probes /tmp/c2-j.copy' | tr -d '\r')"
  expect "$os: the raw bbolt journal holds no secret" "$(host $os 'grep -cF -f /root/c2.secret /tmp/c2-j.copy; true' | tr -d '\r')" 0
  host $os 'rm -f /tmp/c2-j.copy'
  expect "$os: journal-dump lists the tasks (4, plus the second odoo_files on debian)" "$(host $os 'cp /var/lib/shiso-agent/journal.db /tmp/c2-j.copy; shiso-agent journal-dump /tmp/c2-j.copy | head -1; rm -f /tmp/c2-j.copy' | tr -d '\r' | sed 's/.*schema [0-9]*, \([0-9]*\) tasks/\1/')" "$([ $os = debian ] && echo 5 || echo 4)"
  expect "$os: control: journald has the agent's lines" "$(host $os 'journalctl -u shiso-agent --no-pager | grep -c "task"' | tr -d '\r' | awk '$1>0{print "yes"} $1==0{print "no"}')" yes
  expect "$os: no agent or helper log line holds the secret" "$(host $os 'journalctl -u shiso-agent -u shiso-agent-helper --no-pager | grep -cF -f /root/c2.secret; true' | tr -d '\r')" 0
done
expect "the platform's own logs hold no secret" "$(dev "cat /tmp/c2-runserver.log /tmp/c2-worker.log /tmp/c2-dispatcher.log | grep -cF -f $SECRETF; true" | tr -d '\r')" 0

echo
echo "=== C2: $PASSES passed, $FAILS failed"
[ "$FAILS" -eq 0 ]
