#!/usr/bin/env bash
# C4 acceptance, host-driven: adopt F1-F6 through the API and watch them with the 15-minute
# re-scan schedule, end to end (real agent and helper, worker, dispatcher, Temporal Schedule).
#
#   bash deploy/dev/fixtures/m03/build.sh --stub
#   bash scripts/acceptance/c4_adopt.sh
#
# Checks: scans of both fixture hosts; adoption through POST /api/v1/resources/<id>/accept (an
# administrator, and a scoped adopter who cannot assign to another client's environment by guessing
# its ID and does not see client B's databases on the shared F2 runtime); F2 shared with both
# clients in its affected scope; capabilities (observe enabled, nothing else ever enabled); the
# schedule existing once after three worker starts; a scheduled re-scan (triggered, instead of
# waiting 15 minutes) updating last_seen and the container State of a stopped service and making a
# drift proposal for a changed port; the planted secret (never printed) absent from the audit table
# and from every table, with positive controls. Stub mode only. The agents are removed, the
# configuration restored, the schedule deleted and everything it adopted released at the end.
set -u
cd "$(dirname "$0")/../.."
export MSYS_NO_PATHCONV=1
DC=(docker compose ${SHISO_COMPOSE_PROJECT:+-p "$SHISO_COMPOSE_PROJECT"} -f deploy/dev/compose.yaml)
PLATFORM=http://127.0.0.1:8000
PY=/tmp/venv/bin/python
FIX=deploy/dev/fixtures/m03
RANGE='export SHISO_AGENT_PROTOCOL_ACCEPTED=1-2 SHISO_AGENT_PROTOCOL_MUTATION=2-2 SHISO_TASK_QUEUE=acceptance-c4'  # own queue: the worker's schedule reconcile must not touch the dev stack's
# shellcheck source=scripts/acceptance/lib.sh
. scripts/acceptance/lib.sh
admin() { dev "$RANGE; $PY scripts/acceptance/a4_admin.py $*" | tr -d '\r'; }
c4() { dev "$RANGE; $PY scripts/acceptance/c4_check.py $*" | tr -d '\r'; }

[ -f "$FIX/.state/planted-secret" ] || { echo "no fixtures built: run $FIX/build.sh --stub first"; exit 1; }
MODE=$(tr -d '\r\n' <"$FIX/.state/mode")
[ "$MODE" = stub ] || { echo "c4_adopt.sh needs the stub fixtures (built: $MODE)"; exit 1; }
SECRETF=/workspaces/shiso/$FIX/.state/planted-secret
D() { "${DC[@]}" exec -T dind docker -H unix:///dind/docker.sock "$@"; }

start_platform_c4() { # the four processes; the main worker creates the re-scan schedule (lease sweep off)
  local env="export UV_PROJECT_ENVIRONMENT=/tmp/venv; $RANGE; cd /workspaces/shiso"
  "${DC[@]}" exec -d -T dev bash -c "$env; exec $PY platform/manage.py runserver 0.0.0.0:8000 --noreload >/tmp/c4-runserver.log 2>&1"
  "${DC[@]}" exec -d -T dev bash -c "$env; SHISO_LEASE_SWEEP_SCHEDULE=0 SHISO_DISCOVERY_SCHEDULE=1 SHISO_PRUNE_SCHEDULES=0 SHISO_COMMAND_SCHEDULES=0 exec $PY platform/manage.py run_worker >/tmp/c4-worker.log 2>&1"
  "${DC[@]}" exec -d -T dev bash -c "$env; exec $PY platform/manage.py run_background_worker >/tmp/c4-background.log 2>&1"
  "${DC[@]}" exec -d -T dev bash -c "$env; exec $PY platform/manage.py run_dispatcher >/tmp/c4-dispatcher.log 2>&1"
}

HID=()
cleanup() {
  echo "--- cleaning up"
  c4 release "${HID[@]}" >/dev/null 2>&1
  c4 schedule-delete >/dev/null 2>&1
  stop_platform
  for os in debian ubuntu; do
    host $os 'systemctl disable --now shiso-agent.service shiso-agent-helper.service shiso-agent-update.path >/dev/null 2>&1
      rm -f /etc/systemd/system/shiso-agent*.service /etc/systemd/system/shiso-agent-update.path /usr/local/bin/shiso-agent /usr/local/bin/shiso-agent-helper /root/c4.secret /root/enrol.token
      rm -rf /var/lib/shiso-agent /var/lib/shiso-agent-update /etc/shiso-agent/agent.toml /run/shiso-agent-helper
      userdel shiso-agent 2>/dev/null; groupdel shiso-agent 2>/dev/null; systemctl daemon-reload' >/dev/null 2>&1
  done
  host debian 'sed -i "s/^http_port = 8070/http_port = 8069/" /opt/acme/odoo.conf; rm -rf /srv/m03; [ -f /root/helper.toml.c4bak ] && mv /root/helper.toml.c4bak /etc/shiso-agent/helper.toml' >/dev/null 2>&1
  host ubuntu 'rm -f /etc/shiso-agent/helper.toml; rmdir /etc/shiso-agent 2>/dev/null' >/dev/null 2>&1
  D start shop-odoo-1 >/dev/null 2>&1
  [ -n "${C4_KEEP:-}" ] || dev "rm -f /tmp/c4-*.log" >/dev/null 2>&1
  echo "agents removed, schedule deleted, adoption released, platform stopped; fixtures as they were"
}
trap cleanup EXIT

scan_done() { case "$(admin scan-state "$1" | cut -d' ' -f1)" in succeeded | failed | needs_attention) true ;; *) false ;; esac; }
run_scan() { # run_scan HOST_ID -> prints the operation id; waits for its end
  local op
  op=$(admin scan "$1")
  wait_for 240 scan_done "$op"
  echo "$op"
}
report() { # turn the PASS/FAIL lines of c4_check.py into this script's counts
  local line
  while IFS= read -r line; do
    case $line in PASS*) ok "${line#PASS  }" ;; FAIL*) bad "${line#FAIL  }" ;; esac
  done <<<"$1"
}

echo "=== C4 adoption and re-scan on the stub fixtures $(date -u +%FT%TZ)"
echo "--- preparing: dev stack, fixture hosts and containers, agent build, platform"
"${DC[@]}" up -d >/dev/null 2>&1 || { echo "cannot start the dev stack"; exit 1; }
"${DC[@]}" --profile hosts up -d --no-recreate dind host-debian host-ubuntu >/dev/null 2>&1 || { echo "cannot start the fixture hosts"; exit 1; }
for os in debian ubuntu; do
  wait_for 60 host "$os" 'state=$(systemctl is-system-running 2>/dev/null); [ "$state" = running ] || [ "$state" = degraded ]' || { echo "$os did not boot"; exit 1; }
done
D start shop-db-1 shop-odoo-1 erp18-db-1 erp18-odoo-1 erp19-odoo-1 >/dev/null 2>&1
host ubuntu 'pgrep -f /usr/local/bin/supervisord >/dev/null' || "${DC[@]}" exec -d -T host-ubuntu runuser -u deploy -- /usr/local/bin/supervisord
host debian 'systemctl start odoo18.service odoo19.service' >/dev/null 2>&1
host ubuntu 'systemctl start odoo-shop.service' >/dev/null 2>&1
dev "test -x $PY || uv sync --locked >/dev/null 2>&1; scripts/migrate.sh >/dev/null 2>&1" || { echo "venv or migrations failed"; exit 1; }
build_agent | tail -1 | cut -c1-150 | sed 's/^/agent build: /'
stop_platform
c4 schedule-delete >/dev/null 2>&1
start_platform_c4
for os in debian ubuntu; do
  wait_for 90 host "$os" "curl -fsS $PLATFORM/healthz" || { echo "the platform is not reachable from $os"; exit 1; }
done
expect "the platform is three processes" "$(platform_processes)" 3

echo
echo "=== 1. Agents on both fixture hosts; Compose configurations readable; first scans"
declare -A H
for os in debian ubuntu; do
  read -r H[$os] TOKEN < <(admin new-host "c4-$os-$(date +%s)")
  out=$(install_line $os "$TOKEN")
  rc=$?
  TOKEN=
  expect "$os: install.sh exits 0" "$rc" 0
  HID+=("${H[$os]}")
done
host debian 'cp /etc/shiso-agent/helper.toml /root/helper.toml.c4bak'
"${DC[@]}" exec -T dind tar -C /srv -c m03 | "${DC[@]}" exec -T -i host-debian tar -x -C /srv
host debian 'sed -i "s#^allow_paths = \[#allow_paths = [\"/srv/m03/*/odoo.conf\", #" /etc/shiso-agent/helper.toml; systemctl restart shiso-agent-helper.service'
wait_for 30 host debian 'runuser -u shiso-agent -- shiso-agent helper-status'
run_scan "${H[debian]}" >/dev/null
run_scan "${H[ubuntu]}" >/dev/null
note "inventory: $(admin inventory "${H[debian]}" | wc -l) resources on debian, $(admin inventory "${H[ubuntu]}" | wc -l) on ubuntu"

echo
echo "=== 2. Adoption through the API (acceptance 1, 2, 3, 6)"
report "$(c4 adopt "${H[debian]}" "${H[ubuntu]}")"
BEFORE=$(admin inventory "${H[debian]}" | sort | md5sum)
run_scan "${H[debian]}" >/dev/null
expect "a re-scan creates no resource and changes no state" "$(admin inventory "${H[debian]}" | sort | md5sum)" "$BEFORE"

echo
echo "=== 3. The re-scan schedule exists once after three worker starts (acceptance 4)"
for i in 1 2; do
  stop_platform
  start_platform_c4
  wait_for 90 host debian "curl -fsS $PLATFORM/healthz"
  sleep 5
done
expect "the schedule exists once" "$(c4 schedule-count)" 1

echo
echo "=== 4. A scheduled re-scan updates last_seen and status and makes a drift proposal"
SEEN=$(c4 seen "${H[debian]}" shop/odoo)
note "before: ${SEEN}"
D stop shop-odoo-1 >/dev/null 2>&1
host debian 'sed -i "s/^http_port = 8069/http_port = 8070/" /opt/acme/odoo.conf'
c4 schedule-trigger
seen_moved() { [ "$(c4 seen "${H[debian]}" shop/odoo | cut -d' ' -f1)" != "$(cut -d' ' -f1 <<<"$SEEN")" ]; }
wait_for 300 seen_moved || bad "no scheduled re-scan happened within 300 s"
note "after: $(c4 seen "${H[debian]}" shop/odoo)"
sleep 3
report "$(c4 rescan "${H[debian]}" "$(cut -d' ' -f1 <<<"$SEEN")")"

echo
echo "=== 5. The planted secret (never printed; counts only) (acceptance 5)"
host debian 'umask 077; cat > /root/c4.secret' <"$FIX/.state/planted-secret"
nonzero() { if [ "${2:-0}" -ge 1 ] 2>/dev/null; then ok "$1"; else bad "$1 (got '$2')"; fi; }
nonzero "control: the secret is in F1's configuration on host-debian" "$(host debian 'grep -cF -f /root/c4.secret /opt/acme/odoo.conf' | tr -d '\r')"
report "$(c4 secret "$SECRETF")"
scan=$(admin secret-scan-all "$SECRETF")
expect "no row of any platform table holds the secret, and the search finds a planted one (control)" "$(sed 's/tables=[0-9]* //' <<<"$scan")" "rows_with_secret=0 control=1"
expect "the platform's own logs hold no secret" "$(dev "cat /tmp/c4-runserver.log /tmp/c4-worker.log /tmp/c4-dispatcher.log | grep -cF -f $SECRETF; true" | tr -d '\r')" 0

echo
echo "=== C4: $PASSES passed, $FAILS failed"
[ "$FAILS" -eq 0 ]
