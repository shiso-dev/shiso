#!/usr/bin/env bash
# A6 acceptance: the root read-only helper on real systemd fixture hosts (Debian 12, Ubuntu 24.04),
# installed by install.sh, against the Docker-in-Docker sidecar (never the real Docker socket).
#
# Run from the repository root on the Windows host (Git Bash) or any shell with `docker compose`:
#     bash scripts/acceptance/a6_helper.sh
# To keep clear of another checkout's stack: SHISO_COMPOSE_PROJECT=shiso-a6 bash scripts/...
# Needs Docker and the dev stack's .env. It builds the agent and helper, starts the fixtures
# (compose profile `hosts`: dind, host-debian, host-ubuntu) and a platform server inside the dev
# container, prints PASS or FAIL for every step, and on the way out stops what it started.
# Enrolment tokens are kept in shell variables and never printed. The fixtures' test files are fake.
set -u
cd "$(dirname "$0")/../.."
export MSYS_NO_PATHCONV=1

DC=(docker compose ${SHISO_COMPOSE_PROJECT:+-p "$SHISO_COMPOSE_PROJECT"} -f deploy/dev/compose.yaml)
PLATFORM=http://127.0.0.1:8000 # the platform as the fixtures see it (socat in the fixture -> dev:8000)
PY=/tmp/venv/bin/python
SOCK=/run/shiso-agent-helper/helper.sock
PASSES=0
FAILS=0
TOKEN=

dev() { "${DC[@]}" exec -T dev bash -c "export UV_PROJECT_ENVIRONMENT=/tmp/venv; $1"; }
host() { "${DC[@]}" exec -T "host-$1" bash -c "$2"; }
dind() { "${DC[@]}" exec -T dind docker -H unix:///dind/docker.sock "$@"; }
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

stop_server() {
  dev 'for p in /proc/[0-9]*; do case "$(tr "\0" " " <$p/cmdline 2>/dev/null)" in
    "/tmp/venv/bin/python platform/manage.py runserver"* | "uv run python platform/manage.py runserver"*) kill ${p#/proc/} ;; esac; done' >/dev/null 2>&1
  true
}

cleanup() {
  echo "--- cleaning up"
  stop_server
  dev "rm -f /tmp/a6-runserver.log" >/dev/null 2>&1
  "${DC[@]}" --profile hosts rm -sf host-debian host-ubuntu dind >/dev/null 2>&1
  echo "fixtures and the Docker-in-Docker sidecar removed, platform server stopped"
}
trap cleanup EXIT

# build_agent: a signed build with a throwaway test key (an unsigned one cannot be installed: the
# installer checks the signature against the key it is told to pin). release_key prints that key.
build_agent() {
  dev "k=/tmp/accept-release.key; [ -f \$k ] || $PY scripts/sign_release.py keygen --private-out \$k --public-out \$k.pub >/dev/null; $PY platform/manage.py build_agent_dist --release-key-file \$k.pub --sign-key-file \$k"
}
release_key() { dev 'cat /tmp/accept-release.key.pub' | tr -d '\r'; }
install_line() { # install_line OS TOKEN [extra install.sh options]: the documented one-liner, as root in the fixture
  local os=$1 token=$2
  shift 2
  printf '%s\n' "$token" | host "$os" 'umask 077; cat > /root/enrol.token'
  (set -o pipefail; host "$os" "curl -fsSL $PLATFORM/agent/v1/install.sh | sh -s -- --token-file /root/enrol.token --url $PLATFORM --release-key $(release_key) $*" 2>&1 | redact)
}

# --- talking to the helper ----------------------------------------------------------------------
# rpc OS USER JSON: one request on the helper's socket as USER (root: no runuser); the JSON goes in
# on stdin, so no quoting layer can touch it. Prints the raw reply.
rpc() {
  local os=$1 user=$2 json=$3 who=
  [ "$user" = root ] || who="runuser -u $user --"
  printf '%s' "$json" | "${DC[@]}" exec -T "host-$os" bash -c "$who socat -t5 - UNIX-CONNECT:$SOCK" 2>&1
}
agent() { rpc "$1" shiso-agent "$2"; } # as the agent user
data_of() { sed -n 's/.*"data":"\([^"]*\)".*/\1/p' | base64 -d 2>/dev/null; }
refused() { # refused "description" REPLY CODE: not ok, that error code, and no data at all
  if [[ $2 == *'"ok":false'* && $2 == *"\"error\":\"$3\""* && $2 != *'"data"'* ]]; then ok "$1 -> $3"; else bad "$1 (wanted $3, got: ${2:0:160})"; fi
}
fread() { printf '{"type":"file.read","path":"%s"}' "$1"; }
dget() { printf '{"type":"docker.get","path":"%s"}' "$1"; }

echo "=== A6 acceptance $(date -u +%FT%TZ)"
echo "--- preparing: dev stack, agent and helper build, fixtures, platform server"
"${DC[@]}" up -d >/dev/null 2>&1 || { echo "cannot start the dev stack"; exit 1; }
dev "test -x $PY || uv sync --locked >/dev/null 2>&1; scripts/migrate.sh >/dev/null 2>&1" || { echo "venv or migrations failed"; exit 1; }
build_agent | cut -c1-150 | sed 's/^/build: /'
"${DC[@]}" --profile hosts up -d --build --force-recreate dind host-debian host-ubuntu >/dev/null 2>&1 || { echo "cannot start the fixtures"; exit 1; }
for os in debian ubuntu; do
  wait_for 60 host "$os" 'state=$(systemctl is-system-running 2>/dev/null); [ "$state" = running ] || [ "$state" = degraded ]' || { echo "$os did not boot"; exit 1; }
done
stop_server
"${DC[@]}" exec -d -T dev bash -c "export UV_PROJECT_ENVIRONMENT=/tmp/venv; exec $PY platform/manage.py runserver 0.0.0.0:8000 --noreload >/tmp/a6-runserver.log 2>&1"
for os in debian ubuntu; do
  wait_for 90 host "$os" "curl -fsS $PLATFORM/healthz" || { echo "the platform is not reachable from $os"; exit 1; }
done
echo "fixtures: $(host debian 'grep PRETTY_NAME /etc/os-release' | cut -d= -f2), $(host ubuntu 'grep PRETTY_NAME /etc/os-release' | cut -d= -f2)"
echo "docker-in-docker: $(dind version --format '{{.Server.Version}}') on the sidecar's own socket"

echo
echo "=== 0. The Docker-in-Docker sidecar: private, and the real Docker socket is nowhere"
listeners=$("${DC[@]}" exec -T dind netstat -ltn | tail -n +3 | grep -v 127.0.0.11)
expect "dind: no TCP listener (only Docker's embedded DNS on 127.0.0.11)" "$listeners" ""
cid() { "${DC[@]}" ps -q "$@" | tr -d '\r'; } # container ids, one per line
check "dind: publishes no ports" bash -c '[ -n "$1" ] && [ -z "$(docker port "$1")" ]' _ "$(cid dind)"
for os in debian ubuntu; do
  id=$("${DC[@]}" ps -q "host-$os" | tr -d '\r\n')
  mounts=$(docker inspect --format '{{range .Mounts}}{{.Name}}={{.Destination}} {{end}}' "$id" | tr -d '\r' | sed 's/ *$//')
  note "host-$os mounts: $mounts"
  check "host-$os: its only mount is the dind-socket volume at /dind (no bind mount, no Windows path)" bash -c '[[ $1 == *"dind-socket=/dind" ]] && [[ $1 != *docker.sock* ]] && [[ $1 != *docker_engine* ]]' _ "$mounts"
  check "host-$os: /var/run/docker.sock is the link to the sidecar" host "$os" '[ "$(readlink /var/run/docker.sock)" = /dind/docker.sock ]'
done
others=$(cid dev postgres temporal | tr '\n' ' ')
check "the dev, database and temporal containers do not mount the sidecar's socket volume (and exist)" bash -c '[ -n "$1" ] && ! docker inspect $1 | grep -q dind-socket' _ "$others"
dind rm -f a6-probe >/dev/null 2>&1
dind run -d --name a6-probe --label shiso.a6=probe busybox:1.37 sleep 3600 >/dev/null 2>&1 || { echo "cannot start the test container in the sidecar"; exit 1; }
PROBE_ID=$(dind inspect --format '{{.Id}}' a6-probe | tr -d '\r')
note "test container in the sidecar: a6-probe ${PROBE_ID:0:12}"

echo
echo "=== 1. Installing the helper with install.sh (Ubuntu first without it, then with it)"
read -r HID_U TOKEN < <(admin new-host a6-ubuntu | tr -d '\r')
out=$(install_line ubuntu "$TOKEN" --without-helper); rc=$?
note "$(printf '%s\n' "$out" | tail -3)"
expect "ubuntu: --without-helper installs the agent (exit 0)" "$rc" 0
check "ubuntu: and no helper: no binary, no unit, no config, no socket" host ubuntu '! test -e /usr/local/bin/shiso-agent-helper && ! test -e /etc/systemd/system/shiso-agent-helper.service && ! test -e /etc/shiso-agent/helper.toml && ! test -e '$SOCK
out=$(host ubuntu 'runuser -u shiso-agent -- shiso-agent helper-status' 2>&1); rc=$?
note "$out"
check "ubuntu: helper-status says the helper is not reachable and exits non-zero" bash -c '[ "$1" -ne 0 ] && [[ $2 == *"not reachable"* ]]' _ "$rc" "$out"
TOKEN=$(admin new-token "$HID_U" | tr -d '\r')
out=$(install_line ubuntu "$TOKEN" --replace); rc=$? # default: --with-helper
note "$(printf '%s\n' "$out" | tail -5)"
expect "ubuntu: running the installer again with a new token and the default installs the helper (exit 0)" "$rc" 0
TOKEN=
read -r HID_D TOKEN < <(admin new-host a6-debian | tr -d '\r')
out=$(install_line debian "$TOKEN" --with-helper); rc=$?
note "$(printf '%s\n' "$out" | tail -5)"
expect "debian: install.sh --with-helper exits 0" "$rc" 0
TOKEN=

for os in debian ubuntu; do
  check "$os: shiso-agent-helper.service is active" host "$os" 'systemctl is-active --quiet shiso-agent-helper'
  expect "$os: socket is srw-rw---- root:shiso-agent" "$(host "$os" "stat -c '%A %U:%G' $SOCK")" "srw-rw---- root:shiso-agent"
  expect "$os: helper binary is root-owned 0755" "$(host "$os" 'stat -c "%a %U" /usr/local/bin/shiso-agent-helper')" "755 root"
  expect "$os: helper.toml is root-owned 0644" "$(host "$os" 'stat -c "%a %U:%G" /etc/shiso-agent/helper.toml')" "644 root:root"
  pid=$(host "$os" 'systemctl show shiso-agent-helper -p MainPID --value' | tr -d '\r')
  note "$os helper pid $pid: $(host "$os" "grep -E '^(Uid|CapEff|CapBnd|NoNewPrivs):' /proc/$pid/status | tr '\t\n' '  '")"
  expect "$os: effective capabilities are only CAP_CHOWN and CAP_DAC_READ_SEARCH (0x5)" "$(host "$os" "sed -n 's/^CapEff:\s*//p' /proc/$pid/status" | tr -d '\r')" 0000000000000005
  expect "$os: NoNewPrivs is set" "$(host "$os" "sed -n 's/^NoNewPrivs:\s*//p' /proc/$pid/status" | tr -d '\r')" 1
  for prop in NoNewPrivileges=yes ProtectSystem=strict PrivateNetwork=yes RuntimeDirectory=shiso-agent-helper "CapabilityBoundingSet=cap_chown cap_dac_read_search" RestrictAddressFamilies=AF_UNIX; do
    check "$os: helper unit has $prop" host "$os" "systemctl show shiso-agent-helper -p ${prop%%=*} | grep -qx '$prop'"
  done
  out=$(host "$os" 'runuser -u shiso-agent -- shiso-agent helper-status' 2>&1)
  note "$out"
  check "$os: shiso-agent helper-status prints the helper's version" bash -c '[[ $1 == "helper reachable: version "* ]]' _ "$out"
  check "$os: the agent user cannot read the Odoo config itself" host "$os" '! runuser -u shiso-agent -- cat /etc/odoo/odoo.conf'
  check "$os: nor open the Docker socket itself" host "$os" '! runuser -u shiso-agent -- curl -fsS --unix-socket /var/run/docker.sock http://x/version'
done

echo
echo "=== 2. A caller that is not the shiso-agent user is refused (SO_PEERCRED), on Debian"
host debian 'id a6-intruder >/dev/null 2>&1 || useradd --system -G shiso-agent -s /usr/sbin/nologin a6-intruder'
GOOD=$(fread /etc/odoo/odoo.conf)
r=$(rpc debian a6-intruder "$GOOD")
note "a6-intruder (in group shiso-agent, so the socket file mode lets it connect): ${r:0:120}"
refused "a6-intruder (right group, wrong uid) asking for the Odoo config" "$r" forbidden_peer
r=$(rpc debian root "$GOOD")
note "root: ${r:0:120}"
refused "root asking for the Odoo config" "$r" forbidden_peer
r=$(rpc debian nobody "$GOOD")
note "nobody: ${r:0:120}"
check "nobody (no group access) cannot even connect: permission denied by the socket mode" bash -c '[[ $1 == *"ermission denied"* ]] && [[ $1 != *"\"ok\""* ]]' _ "$r"
r=$(rpc debian a6-intruder '{"type":"helper.status"}')
refused "a6-intruder asking only for the status" "$r" forbidden_peer
check "the helper logged the refused peers by uid, without any file content" host debian 'journalctl -u shiso-agent-helper --no-pager -o cat | grep -q "refused peer" && ! journalctl -u shiso-agent-helper --no-pager -o cat | grep -q fixture-admin'
r=$(rpc debian shiso-agent '{"type":"helper.status"}')
check "shiso-agent itself is served" bash -c '[[ $1 == *"\"ok\":true"* ]]' _ "$r"

echo
echo "=== 3. Path traversal, symlink escapes, non-allow-listed paths, oversize, FIFO and device are refused (Debian)"
host debian 'cd /etc/odoo && ln -sf /etc/shiso-fixture-decoy/decoy.conf escape.conf && ln -sf ../shiso-fixture-decoy/decoy.conf relative.conf \
  && ln -sfn /etc/shiso-fixture-decoy /etc/odoo-link && ln -sf /etc/odoo/odoo.conf alias.conf \
  && truncate -s 2M big.conf && truncate -s 1048576 exact.conf && truncate -s 1048577 over.conf \
  && mkfifo pipe.conf && mknod null.conf c 1 3'
note "$(host debian 'ls -la /etc/odoo | tail -n +4; ls -ld /etc/odoo-link')"
r=$(agent debian "$GOOD")
check "allowed: /etc/odoo/odoo.conf returns the fake config (root-only file, read by the helper)" bash -c '[[ $1 == *"\"ok\":true"* ]] && grep -q "db_user = odoo" <<<"$2" && grep -q fixture-db-not-a-real-secret <<<"$2"' _ "$r" "$(data_of <<<"$r")"
r=$(agent debian "$(fread /etc/systemd/system/odoo-fixture.service)")
check "allowed: a unit file under /etc/systemd/system" bash -c 'grep -q "ExecStart=/bin/sleep infinity" <<<"$1"' _ "$(data_of <<<"$r")"
r=$(agent debian "$(fread /etc/odoo/alias.conf)")
check "allowed: a symlink inside the allow-list that points at another allowed file" bash -c 'grep -q "db_user = odoo" <<<"$1"' _ "$(data_of <<<"$r")"
r=$(agent debian "$(fread /etc/odoo/exact.conf)")
check "allowed: a file of exactly 1 MiB" bash -c '[[ $1 == *"\"ok\":true"* ]]' _ "$r"
note "merged /usr: /lib -> $(host debian 'readlink /lib'); sshd.service -> $(host debian 'readlink -f /etc/systemd/system/sshd.service')"
r=$(agent debian "$(fread /lib/systemd/system/ssh.service)")
check "allowed: a vendor unit via /lib/systemd/system (canonical path /usr/lib/..., a link in the default patterns)" bash -c 'grep -q "^\[Service\]" <<<"$1"' _ "$(data_of <<<"$r")"
r=$(agent debian "$(fread /etc/systemd/system/sshd.service)")
check "allowed: /etc/systemd/system/sshd.service, the alias systemctl enable made (a link into /usr/lib)" bash -c 'grep -q "^\[Service\]" <<<"$1"' _ "$(data_of <<<"$r")"
refused "not allow-listed: /usr/lib/os-release (the link expansion adds no other file)" "$(agent debian "$(fread /usr/lib/os-release)")" refused

refused "traversal: /etc/odoo/../shiso-fixture-decoy/decoy.conf" "$(agent debian "$(fread /etc/odoo/../shiso-fixture-decoy/decoy.conf)")" refused
refused "traversal: /etc/odoo/../../etc/shadow" "$(agent debian "$(fread /etc/odoo/../../etc/shadow)")" refused
refused "traversal: /etc/odoo/../odoo/odoo.conf (even toward an allowed file)" "$(agent debian "$(fread /etc/odoo/../odoo/odoo.conf)")" refused
refused "dot component: /etc/odoo/./odoo.conf" "$(agent debian "$(fread /etc/odoo/./odoo.conf)")" refused
refused "relative path: etc/odoo/odoo.conf" "$(agent debian "$(fread etc/odoo/odoo.conf)")" refused
refused "symlink escape: /etc/odoo/escape.conf -> the decoy" "$(agent debian "$(fread /etc/odoo/escape.conf)")" refused
refused "symlink escape: /etc/odoo/relative.conf -> ../shiso-fixture-decoy/decoy.conf" "$(agent debian "$(fread /etc/odoo/relative.conf)")" refused
refused "directory symlink: /etc/odoo-link/decoy.conf matches the glob, resolves outside" "$(agent debian "$(fread /etc/odoo-link/decoy.conf)")" refused
refused "not allow-listed: the decoy itself" "$(agent debian "$(fread /etc/shiso-fixture-decoy/decoy.conf)")" refused
refused "not allow-listed: /etc/shadow" "$(agent debian "$(fread /etc/shadow)")" refused
refused "not allow-listed: /etc/odoo/odoo.conf.bak (wrong suffix, missing file)" "$(agent debian "$(fread /etc/odoo/odoo.conf.bak)")" refused
refused "not allow-listed: /proc/self/environ" "$(agent debian "$(fread /proc/self/environ)")" refused
refused "oversize: a 2 MiB file" "$(agent debian "$(fread /etc/odoo/big.conf)")" too_large
refused "oversize: 1 MiB + 1 byte" "$(agent debian "$(fread /etc/odoo/over.conf)")" too_large
start=$SECONDS
refused "FIFO: /etc/odoo/pipe.conf" "$(agent debian "$(fread /etc/odoo/pipe.conf)")" refused
check "the FIFO did not block the helper (answered within 4 s)" test $((SECONDS - start)) -le 4
refused "device: /etc/odoo/null.conf is /dev/null" "$(agent debian "$(fread /etc/odoo/null.conf)")" refused
refused "a directory: /etc/odoo" "$(agent debian "$(fread /etc/odoo)")" refused
refused "a path with a NUL byte" "$(agent debian '{"type":"file.read","path":"/etc/odoo/odoo.conf\u0000.conf"}')" refused
refused "unknown request type file.write" "$(agent debian '{"type":"file.write","path":"/etc/odoo/x.conf"}')" refused
refused "unknown request type exec" "$(agent debian '{"type":"exec","unit":"ssh.service"}')" refused
refused "unknown field (no shell, no extras)" "$(agent debian '{"type":"helper.status","shell":"id"}')" bad_request
refused "request over 8 KiB" "$(agent debian "$(printf '{"type":"file.read","path":"/etc/odoo/%s.conf"}' "$(head -c 9000 /dev/zero | tr '\0' a)")")" bad_request
refused "not JSON" "$(agent debian 'GET / HTTP/1.1')" bad_request

echo "--- a real race: a path flipped between a regular file and a symlink to the decoy while it is read"
host debian 'cat > /root/race.sh' <<'RACE'
#!/bin/bash
cd /etc/odoo || exit 1
echo race-regular-file > .real
rm -f /tmp/race-stop
( while [ ! -e /tmp/race-stop ]; do
    ln -sfn /etc/shiso-fixture-decoy/decoy.conf .l2 && mv -T .l2 race.conf
    cp .real .r2 && mv -T .r2 race.conf
  done ) &
n=0; okc=0; leaked=0
end=$((SECONDS + 8))
while [ $SECONDS -lt $end ]; do
  out=$(printf '%s' '{"type":"file.read","path":"/etc/odoo/race.conf"}' | runuser -u shiso-agent -- socat -t5 - UNIX-CONNECT:/run/shiso-agent-helper/helper.sock)
  n=$((n + 1))
  case $out in *'"ok":true'*) okc=$((okc + 1)) ;; esac
  if printf '%s' "$out" | sed -n 's/.*"data":"\([^"]*\)".*/\1/p' | base64 -d | grep -q DECOY; then leaked=$((leaked + 1)); fi
done
touch /tmp/race-stop; wait
echo "requests=$n allowed_reads=$okc leaked=$leaked"
RACE
race=$(host debian 'bash /root/race.sh' | tail -1)
note "$race"
check "race: at least 50 reads were made and the allowed state was served at least once" bash -c 'r=$1; n=${r#requests=}; n=${n%% *}; o=${r#*allowed_reads=}; o=${o%% *}; [ "$n" -ge 50 ] && [ "$o" -ge 1 ]' _ "$race"
check "race: the decoy's content was never returned" bash -c '[[ $1 == *"leaked=0" ]]' _ "$race"
host debian 'rm -f /etc/odoo/race.conf /etc/odoo/.real'

echo
echo "=== 4. Non-GET and non-allow-listed Docker paths are refused (Debian)"
BEFORE=$(dind ps -aq | sort | tr '\n' ' ')
refused "POST /version" "$(agent debian '{"type":"docker.get","path":"/version","method":"POST"}')" refused
refused "POST /containers/json" "$(agent debian '{"type":"docker.get","path":"/containers/json","method":"POST"}')" refused
refused "DELETE the test container" "$(agent debian "{\"type\":\"docker.get\",\"path\":\"/containers/${PROBE_ID:0:12}/json\",\"method\":\"DELETE\"}")" refused
refused "lower-case get" "$(agent debian '{"type":"docker.get","path":"/version","method":"get"}')" refused
refused "unknown request type docker.post" "$(agent debian '{"type":"docker.post","path":"/containers/create"}')" refused
refused "path /containers/create" "$(agent debian "$(dget /containers/create)")" refused
refused "path /images/json" "$(agent debian "$(dget /images/json)")" refused
refused "path /volumes" "$(agent debian "$(dget /volumes)")" refused
refused "path /v1.56/version (a version prefix)" "$(agent debian "$(dget /v1.56/version)")" refused
refused "path /containers/<id>/logs" "$(agent debian "$(dget "/containers/${PROBE_ID:0:12}/logs")")" refused
refused "path /containers/<id>/exec" "$(agent debian "$(dget "/containers/${PROBE_ID:0:12}/exec")")" refused
refused "path /containers/<id>/json/../../version (traversal)" "$(agent debian "$(dget "/containers/${PROBE_ID:0:12}/json/../../version")")" refused
refused "path /containers/ABCDEF123456/json (upper case id)" "$(agent debian "$(dget /containers/ABCDEF123456/json)")" refused
refused "path /containers/abc/json (id too short)" "$(agent debian "$(dget /containers/abc/json)")" refused
refused "path /containers/json?all=true&limit=1 (other query)" "$(agent debian "$(dget '/containers/json?all=true&limit=1')")" refused
refused "path /info?x=1 (query on /info)" "$(agent debian "$(dget '/info?x=1')")" refused
refused "unknown field body" "$(agent debian '{"type":"docker.get","path":"/version","body":"{}"}')" bad_request
expect "the sidecar's container list is unchanged by all of that (no mutation)" "$(dind ps -aq | sort | tr '\n' ' ')" "$BEFORE"

echo
echo "=== 5. Allowed probes return data from the fixtures"
for os in debian ubuntu; do
  echo "--- $os"
  r=$(agent "$os" "$(fread /etc/odoo/odoo.conf)")
  check "$os: file.read returns the test Odoo config" bash -c 'grep -q "db_password = fixture-db-not-a-real-secret" <<<"$1"' _ "$(data_of <<<"$r")"
  r=$(agent "$os" "$(dget /version)")
  note "$os docker.get /version: ${r:0:100}..."
  check "$os: docker.get /version returns the sidecar's version" bash -c '[[ $1 == *"\"status\":200"* ]] && grep -q "\"Version\":\"29.8.1\"" <<<"$2"' _ "$r" "$(data_of <<<"$r")"
  r=$(agent "$os" "$(dget /containers/json)")
  check "$os: docker.get /containers/json lists the test container" bash -c 'grep -q "a6-probe" <<<"$1" && grep -q "${2:0:12}" <<<"$1"' _ "$(data_of <<<"$r")" "$PROBE_ID"
  r=$(agent "$os" "$(dget "/containers/${PROBE_ID:0:12}/json")")
  check "$os: docker.get /containers/{id}/json (12 hex characters) returns it" bash -c 'grep -q "\"Id\":\"$2\"" <<<"$1" && grep -q "shiso.a6" <<<"$1"' _ "$(data_of <<<"$r")" "$PROBE_ID"
  r=$(agent "$os" "$(dget "/containers/$PROBE_ID/json")")
  check "$os: docker.get /containers/{id}/json (64 hex characters) returns it" bash -c 'grep -q "\"Name\":\"/a6-probe\"" <<<"$1"' _ "$(data_of <<<"$r")"
  r=$(agent "$os" "$(dget '/containers/json?all=true')")
  check "$os: docker.get /containers/json?all=true" bash -c 'grep -q a6-probe <<<"$1"' _ "$(data_of <<<"$r")"
  r=$(agent "$os" "$(dget /info)")
  check "$os: docker.get /info" bash -c 'grep -q "\"ContainersRunning\"" <<<"$1"' _ "$(data_of <<<"$r")"
  r=$(agent "$os" '{"type":"systemd.show","unit":"odoo-fixture.service","properties":["ActiveState","SubState","LoadState","FragmentPath"]}')
  out=$(data_of <<<"$r")
  note "$os systemd.show odoo-fixture.service: $(tr '\n' ' ' <<<"$out")"
  check "$os: systemd.show returns ActiveState=active SubState=running for odoo-fixture.service" bash -c 'grep -qx ActiveState=active <<<"$1" && grep -qx SubState=running <<<"$1" && grep -qx FragmentPath=/etc/systemd/system/odoo-fixture.service <<<"$1"' _ "$out"
  pid=$(host "$os" 'systemctl show shiso-agent-helper -p MainPID --value' | tr -d '\r')
  r=$(agent "$os" '{"type":"systemd.show","unit":"shiso-agent-helper.service","properties":["MainPID","User"]}')
  check "$os: systemd.show reports the helper's real MainPID and User=root" bash -c 'grep -qx "MainPID=$2" <<<"$1" && grep -qx User=root <<<"$1"' _ "$(data_of <<<"$r")" "$pid"
done
echo "--- unit and property validation (Debian)"
refused "systemd.show property ExecStart (command lines)" "$(agent debian '{"type":"systemd.show","unit":"odoo-fixture.service","properties":["ExecStart"]}')" refused
r=$(agent debian '{"type":"systemd.show","unit":"odoo-fixture.service","properties":["Environment"]}')
refused "systemd.show property Environment (carries secrets)" "$r" refused
check "the fake secret in the unit's Environment= never appeared" bash -c '[[ $1 != *fixture-env-not-a-real-secret* ]]' _ "$r$(data_of <<<"$r")"
refused "systemd.show property outside the list (--all)" "$(agent debian '{"type":"systemd.show","unit":"odoo-fixture.service","properties":["--all"]}')" refused
refused "systemd.show with no properties" "$(agent debian '{"type":"systemd.show","unit":"odoo-fixture.service"}')" refused
refused "systemd.show unit 'a.service;id'" "$(agent debian '{"type":"systemd.show","unit":"a.service;id","properties":["Id"]}')" refused
refused "systemd.show unit '-h.service'" "$(agent debian '{"type":"systemd.show","unit":"-h.service","properties":["Id"]}')" refused
refused "systemd.show unit ssh.socket" "$(agent debian '{"type":"systemd.show","unit":"ssh.socket","properties":["Id"]}')" refused
refused "systemd.show unit with a path" "$(agent debian '{"type":"systemd.show","unit":"../x.service","properties":["Id"]}')" refused

echo
echo "=== 6. The helper's own log and state"
logs=$(host debian 'journalctl -u shiso-agent-helper --no-pager -o cat | cut -c1-200')
note "$(sed -n '2,4p' <<<"$logs")"
check "the log has no file content or secret (fake values would show)" bash -c '[[ $1 != *fixture-admin* && $1 != *fixture-db* && $1 != *DECOY* ]]' _ "$logs"
check "refused requests are in the log with outcome=refused" bash -c '[[ $1 == *"outcome=refused"* ]]' _ "$logs"


echo
echo "=== 7. The capability is needed: without CAP_DAC_READ_SEARCH the odoo-owned 0640 config is out of reach (Debian)"
note "$(host debian 'stat -c "%U:%G %a %n" /etc/odoo /etc/odoo/odoo.conf')"
host debian 'mkdir -p /etc/systemd/system/shiso-agent-helper.service.d && printf "[Service]\nCapabilityBoundingSet=\nCapabilityBoundingSet=CAP_CHOWN\n" > /etc/systemd/system/shiso-agent-helper.service.d/nocap.conf && systemctl daemon-reload && systemctl restart shiso-agent-helper'
sleep 2
r=$(agent debian "$GOOD")
note "without the capability: ${r:0:100}"
refused "mutation: with CAP_DAC_READ_SEARCH removed, the Odoo config cannot be read" "$r" refused
host debian 'rm -rf /etc/systemd/system/shiso-agent-helper.service.d && systemctl daemon-reload && systemctl restart shiso-agent-helper'
sleep 2
r=$(agent debian "$GOOD")
check "restored: the same request works again with the capability" bash -c 'grep -q "db_user = odoo" <<<"$1"' _ "$(data_of <<<"$r")"
echo
echo "=== A6: $PASSES passed, $FAILS failed"
[ "$FAILS" -eq 0 ]
