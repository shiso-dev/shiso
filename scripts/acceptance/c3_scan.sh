#!/usr/bin/env bash
# C3 acceptance, host-driven: scans of the M03 stub fixtures F1-F6, started the way an operator
# starts them (a host.discover operation through the API), run end to end by the real agent and
# helper, the Temporal worker and the dispatcher, then ingested into the inventory.
#
#   bash deploy/dev/fixtures/m03/build.sh --stub
#   bash scripts/acceptance/c3_scan.sh
#
# Checks: the candidates of F1-F6 (c3_check.py), a second scan creating no Resource row, a
# recreated container keeping its identity, a changed attribute on an adopted resource becoming a
# drift proposal while the resource stays as it was, the planted secret (read from
# deploy/dev/fixtures/m03/.state/planted-secret, never printed) absent from every platform table
# and log with a positive control, and an offline agent giving a failed scan with the TTL reason.
# Stub mode only. It installs the agent on host-debian and host-ubuntu and removes it again; the
# fixtures are left as they were (the configuration it edits is restored). Run from the repository
# root in Git Bash.
set -u
cd "$(dirname "$0")/../.."
export MSYS_NO_PATHCONV=1
DC=(docker compose ${SHISO_COMPOSE_PROJECT:+-p "$SHISO_COMPOSE_PROJECT"} -f deploy/dev/compose.yaml)
PLATFORM=http://127.0.0.1:8000
PY=/tmp/venv/bin/python
FIX=deploy/dev/fixtures/m03
RANGE='export SHISO_AGENT_PROTOCOL_ACCEPTED=1-2 SHISO_AGENT_PROTOCOL_MUTATION=2-2 SHISO_TASK_QUEUE=acceptance-c3'  # own queue: the worker's schedule reconcile must not touch the dev stack's
# shellcheck source=scripts/acceptance/lib.sh
. scripts/acceptance/lib.sh
admin() { dev "$RANGE; $PY scripts/acceptance/a4_admin.py $*" | tr -d '\r'; }

[ -f "$FIX/.state/planted-secret" ] || { echo "no fixtures built: run $FIX/build.sh --stub first"; exit 1; }
MODE=$(tr -d '\r\n' <"$FIX/.state/mode")
[ "$MODE" = stub ] || { echo "c3_scan.sh needs the stub fixtures (built: $MODE)"; exit 1; }
SECRETF=/workspaces/shiso/$FIX/.state/planted-secret
D() { "${DC[@]}" exec -T dind docker -H unix:///dind/docker.sock "$@"; }

start_platform_c3() { # the same three processes as lib.sh's start_platform, with the C2 protocol range
  local env="export UV_PROJECT_ENVIRONMENT=/tmp/venv; $RANGE; cd /workspaces/shiso"
  "${DC[@]}" exec -d -T dev bash -c "$env; exec $PY platform/manage.py runserver 0.0.0.0:8000 --noreload >/tmp/c3-runserver.log 2>&1"
  "${DC[@]}" exec -d -T dev bash -c "$env; SHISO_LEASE_SWEEP_SCHEDULE=0 SHISO_DISCOVERY_SCHEDULE=0 SHISO_PRUNE_SCHEDULES=0 SHISO_COMMAND_SCHEDULES=0 exec $PY platform/manage.py run_worker >/tmp/c3-worker.log 2>&1"
  "${DC[@]}" exec -d -T dev bash -c "$env; exec $PY platform/manage.py run_dispatcher >/tmp/c3-dispatcher.log 2>&1"
}

cleanup() {
  echo "--- cleaning up"
  stop_platform
  for os in debian ubuntu; do
    host $os 'systemctl disable --now shiso-agent.service shiso-agent-helper.service shiso-agent-update.path >/dev/null 2>&1
      rm -f /etc/systemd/system/shiso-agent*.service /etc/systemd/system/shiso-agent-update.path /usr/local/bin/shiso-agent /usr/local/bin/shiso-agent-helper /root/c3.secret /root/enrol.token
      rm -rf /var/lib/shiso-agent /var/lib/shiso-agent-update /etc/shiso-agent/agent.toml /run/shiso-agent-helper
      userdel shiso-agent 2>/dev/null; groupdel shiso-agent 2>/dev/null; systemctl daemon-reload' >/dev/null 2>&1
  done
  host debian 'sed -i "s/^http_port = 8070/http_port = 8069/" /opt/acme/odoo.conf; rm -rf /srv/m03; [ -f /root/helper.toml.c3bak ] && mv /root/helper.toml.c3bak /etc/shiso-agent/helper.toml' >/dev/null 2>&1
  host ubuntu 'rm -f /etc/shiso-agent/helper.toml; rmdir /etc/shiso-agent 2>/dev/null' >/dev/null 2>&1
  [ -n "${C3_KEEP:-}" ] || dev "rm -f /tmp/c3-*.log" >/dev/null 2>&1
  echo "agents removed, platform stopped; fixtures untouched"
}
trap cleanup EXIT

scan_done() { case "$(admin scan-state "$1" | cut -d' ' -f1)" in succeeded | failed | needs_attention) true ;; *) false ;; esac; }
run_scan() { # run_scan HOST_ID -> prints the operation id; waits for its end
  local op
  op=$(admin scan "$1")
  wait_for 240 scan_done "$op"
  echo "$op"
}
resource_count() { dev "$PY scripts/acceptance/a4_admin.py inventory $1 | wc -l" | tr -d '\r '; }

echo "=== C3 scans on the stub fixtures $(date -u +%FT%TZ)"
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
start_platform_c3
for os in debian ubuntu; do
  wait_for 90 host "$os" "curl -fsS $PLATFORM/healthz" || { echo "the platform is not reachable from $os"; exit 1; }
done
expect "the platform is three processes" "$(platform_processes)" 3

echo
echo "=== 1. Install the agent on both fixture hosts; make the Compose configurations readable"
declare -A HID
for os in debian ubuntu; do
  read -r HID[$os] TOKEN < <(admin new-host "c3-$os-$(date +%s)")
  out=$(install_line $os "$TOKEN"); rc=$?
  TOKEN=
  expect "$os: install.sh exits 0" "$rc" 0
  expect "$os: shiso-agent.service is active" "$(host $os 'systemctl show shiso-agent -p ActiveState --value' | tr -d '\r')" active
done
host debian 'cp /etc/shiso-agent/helper.toml /root/helper.toml.c3bak'
"${DC[@]}" exec -T dind tar -C /srv -c m03 | "${DC[@]}" exec -T -i host-debian tar -x -C /srv
host debian 'sed -i "s#^allow_paths = \[#allow_paths = [\"/srv/m03/*/odoo.conf\", #" /etc/shiso-agent/helper.toml; systemctl restart shiso-agent-helper.service'
wait_for 30 host debian 'runuser -u shiso-agent -- shiso-agent helper-status'

echo
echo "=== 2. First scans, started through the API (no approval step: the action is read only)"
OP_D=$(run_scan "${HID[debian]}")
OP_U=$(run_scan "${HID[ubuntu]}")
expect "debian: the operation and the scan succeeded" "$(admin scan-state "$OP_D" | cut -d' ' -f1-2)" "succeeded succeeded"
expect "ubuntu: the operation and the scan succeeded" "$(admin scan-state "$OP_U" | cut -d' ' -f1-2)" "succeeded succeeded"
expect "ubuntu: F5/F6, the scan is partial and says so" "$(admin scan-state "$OP_U" | cut -d' ' -f3)" "partial=1"
note "$(admin scan-state "$OP_U")"
res=$(dev "$PY scripts/acceptance/c3_check.py ${HID[debian]} ${HID[ubuntu]}" | tr -d '\r')
while IFS= read -r line; do
  case $line in PASS*) ok "${line#PASS  }" ;; FAIL*) bad "${line#FAIL  }" ;; esac
done <<<"$res"

echo
echo "=== 3. A second scan creates no resource; a recreated container keeps its identity"
BEFORE=$(admin inventory "${HID[debian]}" | sort | md5sum)
COUNT=$(resource_count "${HID[debian]}")
SHOP_BEFORE=$(D inspect -f '{{.Id}}' shop-odoo-1)
run_scan "${HID[debian]}" >/dev/null
expect "a second scan creates no Resource row" "$(resource_count "${HID[debian]}")" "$COUNT"
expect "and the same resources are there" "$(admin inventory "${HID[debian]}" | sort | md5sum)" "$BEFORE"
"${DC[@]}" exec -T -e M03_SECRET="$(tr -d '\r\n' <"$FIX/.state/planted-secret")" dind docker -H unix:///dind/docker.sock compose -f /srv/m03/shop/compose.yaml up -d --force-recreate odoo >/dev/null 2>&1
SHOP_AFTER=$(D inspect -f '{{.Id}}' shop-odoo-1)
check "the shop container was really recreated (its Docker ID changed)" test "$SHOP_BEFORE" != "$SHOP_AFTER"
run_scan "${HID[debian]}" >/dev/null
expect "after the recreation: still no new Resource row" "$(resource_count "${HID[debian]}")" "$COUNT"
expect "after the recreation: the same resources, shop/odoo among them" "$(admin inventory "${HID[debian]}" | sort | md5sum)" "$BEFORE"
check "shop/odoo is still one candidate resource" bash -c '[[ $1 == "runtime|shop/odoo|candidate" ]]' _ "$(admin inventory "${HID[debian]}" | grep '^runtime|shop/odoo|')"

echo
echo "=== 4. A changed attribute on an adopted resource is a proposal; the resource is not changed"
admin adopt "${HID[debian]}" odoo18.service
expect "before: no proposal, http_port 8069" "$(admin drift "${HID[debian]}" odoo18.service http_port)" "0 8069 adopted -"
host debian 'sed -i "s/^http_port = 8069/http_port = 8070/" /opt/acme/odoo.conf; grep -c "^http_port = 8070" /opt/acme/odoo.conf' >/dev/null
run_scan "${HID[debian]}" >/dev/null
expect "after: one open proposal for http_port; the adopted resource still says 8069" "$(admin drift "${HID[debian]}" odoo18.service http_port)" "1 8069 adopted http_port"
host debian 'sed -i "s/^http_port = 8070/http_port = 8069/" /opt/acme/odoo.conf'

echo
echo "=== 5. The planted secret (never printed; counts only)"
for os in debian ubuntu; do host $os 'umask 077; cat > /root/c3.secret' <"$FIX/.state/planted-secret"; done
scan=$(admin secret-scan-all "$SECRETF")
expect "no row of any platform table holds the secret, and the search finds a planted one (control)" "$(sed 's/tables=[0-9]* //' <<<"$scan")" "rows_with_secret=0 control=1"
nonzero() { if [ "${2:-0}" -ge 1 ] 2>/dev/null; then ok "$1"; else bad "$1 (got '$2')"; fi; }
nonzero "control: the secret is in F1's configuration on host-debian" "$(host debian 'grep -cF -f /root/c3.secret /opt/acme/odoo.conf' | tr -d '\r')"
nonzero "control: and in F5's configuration on host-ubuntu" "$(host ubuntu 'grep -cF -f /root/c3.secret /opt/shop/odoo.conf' | tr -d '\r')"
nonzero "control: the platform has stored scans (resources exist)" "$(resource_count "${HID[debian]}")"
expect "the platform's own logs hold no secret" "$(dev "cat /tmp/c3-runserver.log /tmp/c3-worker.log /tmp/c3-dispatcher.log | grep -cF -f $SECRETF; true" | tr -d '\r')" 0

echo
echo "=== 6. An offline agent: the scan fails with the TTL reason (task TTL 3 s for this step)"
stop_platform
admin setting fleet.task_ttl_seconds 3 # a setting now, not an environment variable
start_platform_c3
wait_for 60 host debian "curl -fsS $PLATFORM/healthz"
host ubuntu 'systemctl stop shiso-agent.service'
OP_X=$(run_scan "${HID[ubuntu]}")
state=$(admin scan-state "$OP_X")
expect "the operation and the scan failed" "$(cut -d' ' -f1-2 <<<"$state")" "failed failed"
check "the reason is the TTL one, from the first task: $(cut -d' ' -f3- <<<"$state")" bash -c '[[ $1 == *"reason=discover.systemd: expired: the agent never asked for the task"* ]]' _ "$state"
host ubuntu 'systemctl start shiso-agent.service'
admin setting fleet.task_ttl_seconds 600

echo
echo "=== C3: $PASSES passed, $FAILS failed"
[ "$FAILS" -eq 0 ]
