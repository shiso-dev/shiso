#!/usr/bin/env bash
# M03 exit gate, host-driven (C5): discovery and adoption of the fixtures F1-F6 end to end, with the
# real agent and helper on systemd and Docker, a real platform (web server, worker, dispatcher) and,
# in real mode, the owner's Odoo 18 and 19 Enterprise images. docs/evidence/M03.md.
#
#   bash deploy/dev/fixtures/m03/build.sh --real        # the gate runs on whichever mode was built last
#   bash scripts/acceptance/m03_gate.sh
#   M03_SKIP_FINGERPRINT=1 bash scripts/acceptance/m03_gate.sh    # mutation runs: no D11 fingerprints
#
# Sections: 1 install and make the Compose configurations readable; 2 D11 fingerprint A; 3 scans of
# both hosts and the facts of F1-F6 (c3_check.py); 4 a second scan creates nothing; 5 adoption through
# the API, scoped (c4_check.py); 6 drift on an adopted resource (a port edited on the host, restored);
# 7 D11 fingerprint B must equal A, and the positive control; 8 the planted secret (never printed)
# across every platform table, the platform logs, the agent and helper journald logs and the raw bbolt
# journal, each search with a positive control; 9 a recreated container keeps its identity; 10 the
# owner's containers on the Windows Docker daemon are unchanged. The fingerprint window (A to B) holds
# only scans, adoption and the drift edit that is put back: installs, mirrors and container changes
# are outside it. The agents are removed, the configuration restored and the adoption released at the end.
set -u
cd "$(dirname "$0")/../.."
export MSYS_NO_PATHCONV=1
DC=(docker compose ${SHISO_COMPOSE_PROJECT:+-p "$SHISO_COMPOSE_PROJECT"} -f deploy/dev/compose.yaml)
PLATFORM=http://127.0.0.1:8000
PY=/tmp/venv/bin/python
FIX=deploy/dev/fixtures/m03
RANGE='export SHISO_AGENT_PROTOCOL_ACCEPTED=1-2 SHISO_AGENT_PROTOCOL_MUTATION=2-2 SHISO_TASK_QUEUE=acceptance-m03'  # own queue: the worker's schedule reconcile must not touch the dev stack's
# shellcheck source=scripts/acceptance/lib.sh
. scripts/acceptance/lib.sh
admin() { dev "$RANGE; $PY scripts/acceptance/a4_admin.py $*" | tr -d '\r'; }
c4() { dev "$RANGE; $PY scripts/acceptance/c4_check.py $*" | tr -d '\r'; }
nonzero() { if [ "${2:-0}" -ge 1 ] 2>/dev/null; then ok "$1"; else bad "$1 (got '$2')"; fi; }
report() { # turn the PASS/FAIL lines of a check script into this script's counts
  local line
  while IFS= read -r line; do
    case $line in PASS*) ok "${line#PASS  }" ;; FAIL*) bad "${line#FAIL  }" ;; esac
  done <<<"$1"
}

[ -f "$FIX/.state/planted-secret" ] || { echo "no fixtures built: run $FIX/build.sh --real first"; exit 1; }
MODE=$(tr -d '\r\n' <"$FIX/.state/mode")
SECRETF=/workspaces/shiso/$FIX/.state/planted-secret
D() { "${DC[@]}" exec -T dind docker -H unix:///dind/docker.sock "$@"; }
FPDIR=$(mktemp -d)

# The owner's containers on the Windows daemon (everything except this compose project): ID, name,
# image and state. The same function build.sh uses. `docker ps` only reads.
PROJECT=${SHISO_COMPOSE_PROJECT:-shiso-dev}
owner_containers() { docker ps -a --no-trunc --format '{{.ID}} {{.Names}} {{.Image}} {{.State}} {{.Label "com.docker.compose.project"}}' | grep -v " $PROJECT\$" | sort; }
OWNER_BEFORE=$(owner_containers)

start_platform_m03() { # the three processes, with the C2 protocol range (observations only) and no schedules
  local env="export UV_PROJECT_ENVIRONMENT=/tmp/venv; $RANGE; cd /workspaces/shiso"
  "${DC[@]}" exec -d -T dev bash -c "$env; exec $PY platform/manage.py runserver 0.0.0.0:8000 --noreload >/tmp/m03-runserver.log 2>&1"
  "${DC[@]}" exec -d -T dev bash -c "$env; SHISO_LEASE_SWEEP_SCHEDULE=0 SHISO_DISCOVERY_SCHEDULE=0 SHISO_PRUNE_SCHEDULES=0 SHISO_COMMAND_SCHEDULES=0 exec $PY platform/manage.py run_worker >/tmp/m03-worker.log 2>&1"
  "${DC[@]}" exec -d -T dev bash -c "$env; exec $PY platform/manage.py run_dispatcher >/tmp/m03-dispatcher.log 2>&1"
}

HID=()
cleanup() {
  echo "--- cleaning up"
  c4 release "${HID[@]}" >/dev/null 2>&1
  stop_platform
  for os in debian ubuntu; do
    host $os 'systemctl disable --now shiso-agent.service shiso-agent-helper.service shiso-agent-update.path >/dev/null 2>&1
      rm -f /etc/systemd/system/shiso-agent*.service /etc/systemd/system/shiso-agent-update.path /usr/local/bin/shiso-agent /usr/local/bin/shiso-agent-helper /root/m03.secret /root/enrol.token /root/m03.conf.*
      rm -rf /var/lib/shiso-agent /var/lib/shiso-agent-update /etc/shiso-agent/agent.toml /run/shiso-agent-helper /tmp/m03-j.copy
      userdel shiso-agent 2>/dev/null; groupdel shiso-agent 2>/dev/null; systemctl daemon-reload' >/dev/null 2>&1
  done
  host debian 'sed -i "s/^http_port = 8070/http_port = 8069/" /opt/acme/odoo.conf; rm -rf /srv/m03; [ -f /root/helper.toml.m03bak ] && mv /root/helper.toml.m03bak /etc/shiso-agent/helper.toml' >/dev/null 2>&1
  host ubuntu 'rm -f /etc/shiso-agent/helper.toml; rmdir /etc/shiso-agent 2>/dev/null' >/dev/null 2>&1
  D start shop-odoo-1 >/dev/null 2>&1
  rm -rf "$FPDIR"
  [ -n "${M03_KEEP:-}" ] || dev "rm -f /tmp/m03-*.log" >/dev/null 2>&1
  echo "agents removed, adoption released, platform stopped; fixtures as they were"
}
trap cleanup EXIT

scan_done() { case "$(admin scan-state "$1" | cut -d' ' -f1)" in succeeded | failed | needs_attention) true ;; *) false ;; esac; }
run_scan() { # run_scan HOST_ID -> prints the operation id; waits for its end
  local op
  op=$(admin scan "$1")
  wait_for 900 scan_done "$op"
  echo "$op"
}
resource_count() { dev "$PY scripts/acceptance/a4_admin.py inventory $1 | wc -l" | tr -d '\r '; }

echo "=== M03 gate on the $MODE fixtures $(date -u +%FT%TZ)"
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
start_platform_m03
for os in debian ubuntu; do
  wait_for 90 host "$os" "curl -fsS $PLATFORM/healthz" || { echo "the platform is not reachable from $os"; exit 1; }
done
expect "the platform is three processes" "$(platform_processes)" 3

echo
echo "=== 1. Install the agent on both fixture hosts; make the Compose configurations readable"
declare -A H
for os in debian ubuntu; do
  read -r H[$os] TOKEN < <(admin new-host "m03-$os-$(date +%s)")
  out=$(install_line $os "$TOKEN")
  rc=$?
  TOKEN=
  expect "$os: install.sh exits 0" "$rc" 0
  expect "$os: shiso-agent.service is active" "$(host $os 'systemctl show shiso-agent -p ActiveState --value' | tr -d '\r')" active
  HID+=("${H[$os]}")
done
host debian 'cp /etc/shiso-agent/helper.toml /root/helper.toml.m03bak'
"${DC[@]}" exec -T dind tar -C /srv -c m03 | "${DC[@]}" exec -T -i host-debian tar -x -C /srv
host debian 'sed -i "s#^allow_paths = \[#allow_paths = [\"/srv/m03/*/odoo.conf\", #" /etc/shiso-agent/helper.toml; systemctl restart shiso-agent-helper.service'
wait_for 30 host debian 'runuser -u shiso-agent -- shiso-agent helper-status'

echo
echo "=== 2. D11 fingerprint A: every fixture, agents installed and idle (no scan yet)"
if [ -z "${M03_SKIP_FINGERPRINT:-}" ]; then
  FPA=$FPDIR/a
  A=$(bash scripts/acceptance/fingerprint.sh --dump "$FPA" debian ubuntu dind)
  note "$A"
  expect "the fingerprint lists the three targets" "$(wc -l <<<"$A" | tr -d ' ')" 3
else
  echo "SKIP  fingerprints (M03_SKIP_FINGERPRINT is set: a mutation run)"
fi

echo
echo "=== 3. Scans of both hosts (host.discover through the API) and the facts of F1-F6"
OP_D=$(run_scan "${H[debian]}")
OP_U=$(run_scan "${H[ubuntu]}")
expect "debian: the operation and the scan succeeded" "$(admin scan-state "$OP_D" | cut -d' ' -f1-2)" "succeeded succeeded"
expect "ubuntu: the operation and the scan succeeded" "$(admin scan-state "$OP_U" | cut -d' ' -f1-2)" "succeeded succeeded"
expect "ubuntu: F5/F6, the scan is partial and says so" "$(admin scan-state "$OP_U" | cut -d' ' -f3)" "partial=1"
report "$(dev "$PY scripts/acceptance/c3_check.py ${H[debian]} ${H[ubuntu]}" | tr -d '\r')"

echo
echo "=== 4. A second scan creates no resource and changes nothing"
BEFORE=$(admin inventory "${H[debian]}" | sort | md5sum)
UBEFORE=$(admin inventory "${H[ubuntu]}" | sort | md5sum)
COUNT=$(resource_count "${H[debian]}")
nonzero "control: debian has candidates" "$COUNT"
run_scan "${H[debian]}" >/dev/null
run_scan "${H[ubuntu]}" >/dev/null
expect "debian: a second scan creates no Resource row" "$(resource_count "${H[debian]}")" "$COUNT"
expect "debian: the same resources, kinds and states" "$(admin inventory "${H[debian]}" | sort | md5sum)" "$BEFORE"
expect "ubuntu: the same resources, kinds and states" "$(admin inventory "${H[ubuntu]}" | sort | md5sum)" "$UBEFORE"

echo
echo "=== 5. Adoption through the API: explicit, scoped, capabilities"
report "$(c4 adopt "${H[debian]}" "${H[ubuntu]}")"
ABEFORE=$(admin inventory "${H[debian]}" | sort | md5sum)
run_scan "${H[debian]}" >/dev/null
expect "after adoption a re-scan changes no resource, kind, state or assignment" "$(admin inventory "${H[debian]}" | sort | md5sum)" "$ABEFORE"

echo
echo "=== 6. Drift: a port edited on the host is a proposal; the adopted resource is unchanged"
expect "before: no proposal, http_port 8069" "$(admin drift "${H[debian]}" odoo18.service http_port)" "0 8069 adopted -"
host debian 'sed -i "s/^http_port = 8069/http_port = 8070/" /opt/acme/odoo.conf; grep -c "^http_port = 8070" /opt/acme/odoo.conf' >/dev/null
run_scan "${H[debian]}" >/dev/null
expect "after: one open proposal for http_port; the resource still says 8069 and is adopted" "$(admin drift "${H[debian]}" odoo18.service http_port)" "1 8069 adopted http_port"
host debian 'sed -i "s/^http_port = 8070/http_port = 8069/" /opt/acme/odoo.conf'
expect "the edit is put back" "$(host debian 'grep -c "^http_port = 8069" /opt/acme/odoo.conf' | tr -d '\r')" 1

echo
echo "=== 7. D11: the fixtures after everything above are identical to fingerprint A; positive control"
if [ -z "${M03_SKIP_FINGERPRINT:-}" ]; then
  FPB=$FPDIR/b
  B=$(bash scripts/acceptance/fingerprint.sh --dump "$FPB" debian ubuntu dind)
  note "$B"
  for t in debian ubuntu dind; do
    expect "$t: the fingerprint after the run equals the one before it" "$(grep "^$t " <<<"$B")" "$(grep "^$t " <<<"$A")"
    if [ "$(grep "^$t " <<<"$B")" != "$(grep "^$t " <<<"$A")" ]; then # what moved, without the lines that carry configuration values
      for s in files units containers; do diff "$FPA/$t.$s.txt" "$FPB/$t.$s.txt" | grep -vE '^[<>] (Environment|ExecStart)=' | head -20 | cut -c1-200 | sed "s/^/      $t $s | /"; done
    fi
  done
  # the control: change one file on each target and see the fingerprint move, with the file named
  ctl=$(bash scripts/acceptance/fingerprint.sh --control ubuntu dind)
  report "$ctl"
  F1SUM=$(host debian 'sha256sum /opt/acme/odoo.conf; stat -c "%a %U:%G %s" /opt/acme/odoo.conf' | tr -d '\r')
  host debian 'cp -p /opt/acme/odoo.conf /root/m03.conf.bak && echo "# m03 control" >> /opt/acme/odoo.conf'
  C=$(bash scripts/acceptance/fingerprint.sh --dump "$FPDIR/c" debian)
  host debian 'cat /root/m03.conf.bak > /opt/acme/odoo.conf; rm -f /root/m03.conf.bak'
  check "control: debian, one appended line to /opt/acme/odoo.conf changes the fingerprint" test "$C" != "$(grep '^debian ' <<<"$A")"
  check "control: and the dump names /opt/acme/odoo.conf" bash -c 'diff "$1" "$2" | grep -q "/opt/acme/odoo.conf"' _ "$FPA/debian.files.txt" "$FPDIR/c/debian.files.txt"
  expect "control: the file is restored byte for byte, with its owner and mode" "$(host debian 'sha256sum /opt/acme/odoo.conf; stat -c "%a %U:%G %s" /opt/acme/odoo.conf' | tr -d '\r')" "$F1SUM"
else
  echo "SKIP  fingerprints B and the control (M03_SKIP_FINGERPRINT is set)"
fi

echo
echo "=== 8. The planted secret (never printed; counts only)"
for os in debian ubuntu; do host $os 'umask 077; cat > /root/m03.secret' <"$FIX/.state/planted-secret"; done
nonzero "control: the secret is in F1's configuration on host-debian" "$(host debian 'grep -cF -f /root/m03.secret /opt/acme/odoo.conf' | tr -d '\r')"
expect "control: and in F2's unit file, so on the command line of odoo19.service" "$(host debian 'grep -cF -f /root/m03.secret /etc/systemd/system/odoo19.service' | tr -d '\r')" 1
expect "control: and in the environment of the F3 container" "$(D inspect shop-odoo-1 | grep -cF -f "$FIX/.state/planted-secret")" 1
nonzero "control: and in the F5 configuration on host-ubuntu" "$(host ubuntu 'grep -cF -f /root/m03.secret /opt/shop/odoo.conf' | tr -d '\r')"
scan=$(admin secret-scan-all "$SECRETF")
expect "no row of any platform table (every model, audit and task results included) holds the secret; the search finds a planted one" "$(sed 's/tables=[0-9]* //' <<<"$scan")" "rows_with_secret=0 control=1"
nonzero "control: the platform stored scans, tasks and results" "$(dev "$PY scripts/acceptance/a4_admin.py history ${H[debian]} | wc -l" | tr -d '\r ')"
report "$(c4 secret "$SECRETF")"
expect "the platform's own logs hold no secret" "$(dev "cat /tmp/m03-runserver.log /tmp/m03-worker.log /tmp/m03-dispatcher.log | grep -cF -f $SECRETF; true" | tr -d '\r')" 0
nonzero "control: the platform logs have lines" "$(dev "cat /tmp/m03-runserver.log /tmp/m03-worker.log /tmp/m03-dispatcher.log | wc -l" | tr -d '\r ')"
for os in debian ubuntu; do
  nonzero "$os: control: the raw bbolt journal holds the outputs (the word probes is in the file)" "$(host $os 'cp /var/lib/shiso-agent/journal.db /tmp/m03-j.copy; grep -c probes /tmp/m03-j.copy' | tr -d '\r')"
  expect "$os: the raw bbolt journal holds no secret" "$(host $os 'grep -cF -f /root/m03.secret /tmp/m03-j.copy; true' | tr -d '\r')" 0
  host $os 'rm -f /tmp/m03-j.copy'
  nonzero "$os: control: journald has the agent's task lines" "$(host $os 'journalctl -u shiso-agent --no-pager | grep -c task' | tr -d '\r')"
  nonzero "$os: control: and the helper's" "$(host $os 'journalctl -u shiso-agent-helper --no-pager | wc -l' | tr -d '\r')"
  expect "$os: no agent or helper journald line holds the secret" "$(host $os 'journalctl -u shiso-agent -u shiso-agent-helper --no-pager | grep -cF -f /root/m03.secret; true' | tr -d '\r')" 0
done

echo
echo "=== 9. A recreated container keeps its identity (outside the fingerprint window)"
SHOP_BEFORE=$(D inspect -f '{{.Id}}' shop-odoo-1)
"${DC[@]}" exec -T -e M03_SECRET="$(tr -d '\r\n' <"$FIX/.state/planted-secret")" dind docker -H unix:///dind/docker.sock compose -f /srv/m03/shop/compose.yaml up -d --force-recreate odoo >/dev/null 2>&1
SHOP_AFTER=$(D inspect -f '{{.Id}}' shop-odoo-1)
check "the shop container was really recreated (its Docker ID changed)" test "$SHOP_BEFORE" != "$SHOP_AFTER"
run_scan "${H[debian]}" >/dev/null
expect "after the recreation: still no new Resource row" "$(resource_count "${H[debian]}")" "$COUNT"
expect "after the recreation: the same resources, shop/odoo among them" "$(admin inventory "${H[debian]}" | sort | md5sum)" "$ABEFORE"
check "shop/odoo is still one resource, adopted" bash -c '[[ $1 == "runtime|shop/odoo|adopted" ]]' _ "$(admin inventory "${H[debian]}" | grep '^runtime|shop/odoo|')"

echo
echo "=== 10. The owner's containers on the Windows Docker daemon are unchanged"
OWNER_AFTER=$(owner_containers)
nonzero "control: the snapshot lists the owner's containers ($(wc -l <<<"$OWNER_BEFORE" | tr -d ' '))" "$(wc -l <<<"$OWNER_BEFORE" | tr -d ' ')"
expect "ID, name, image and state of every owner container are the same before and after" "$OWNER_AFTER" "$OWNER_BEFORE"

echo
echo "=== M03 gate ($MODE fixtures): $PASSES passed, $FAILS failed"
[ "$FAILS" -eq 0 ]
