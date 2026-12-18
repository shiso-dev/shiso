#!/usr/bin/env bash
# C1 acceptance 1, on the real fixtures: the new helper requests (dir.list, systemd.list) and the wider
# default allow-list, against the M03 fixtures of whichever mode was built last.
#
#   bash deploy/dev/fixtures/m03/build.sh --stub        # or --real
#   bash scripts/acceptance/c1_helper_fixtures.sh
#
# It builds the helper in the dev container, runs it as root on host-debian (the fixture's
# helper.toml: the default list plus the custom Odoo paths) and on host-ubuntu (the default list only),
# and sends requests as the shiso-agent user over the socket, like a6_helper.sh. It creates the
# shiso-agent user and a few temporary files and removes them again (useradd leaves /etc/passwd- backups, so run
# the fingerprint check before, not after). Run from the repository root in Git Bash; prints PASS or FAIL per step.
set -u
cd "$(dirname "$0")/../.."
export MSYS_NO_PATHCONV=1
DC=(docker compose ${SHISO_COMPOSE_PROJECT:+-p "$SHISO_COMPOSE_PROJECT"} -f deploy/dev/compose.yaml)
SOCK=/run/shiso-agent-helper/helper.sock
PASSES=0
FAILS=0
host() { local os=$1; shift; "${DC[@]}" exec -T "host-$os" bash -c "$*"; }
ok() { PASSES=$((PASSES + 1)); printf 'PASS  %s\n' "$1"; }
bad() { FAILS=$((FAILS + 1)); printf 'FAIL  %s\n' "$1"; }
rpc() { printf '%s' "$2" | host "$1" "runuser -u shiso-agent -- socat -t5 - UNIX-CONNECT:$SOCK" 2>&1 | tr -d '\r'; }
has() { if [[ $3 == *"$2"* ]]; then ok "$1"; else bad "$1 (no $2 in: ${3:0:200})"; fi; }
lacks() { if [[ $3 != *"$2"* ]]; then ok "$1"; else bad "$1 (found $2)"; fi; }
refused() { if [[ $2 == *'"ok":false'* && $2 == *"\"error\":\"$3\""* && $2 != *'"entries"'* && $2 != *'"data"'* ]]; then ok "$1 -> $3"; else bad "$1 (wanted $3, got: ${2:0:160})"; fi; }
ls_() { printf '{"type":"dir.list","path":"%s"}' "$1"; }
rd() { printf '{"type":"file.read","path":"%s"}' "$1"; }
data_of() { sed -n 's/.*"data":"\([^"]*\)".*/\1/p' | base64 -d 2>/dev/null; }

cleanup() {
  for os in debian ubuntu; do
    host $os 'pkill -f shiso-agent-helper-c1; rm -rf /usr/local/bin/shiso-agent-helper-c1 /run/shiso-agent-helper /tmp/helper-c1.log; userdel shiso-agent 2>/dev/null; groupdel shiso-agent 2>/dev/null; true' >/dev/null 2>&1
  done
  host debian 'rm -rf /opt/acme/custom/c1-big /opt/acme/custom/c1-escape' >/dev/null 2>&1
}
trap cleanup EXIT

echo "=== C1 helper requests on the fixtures $(date -u +%FT%TZ)"
"${DC[@]}" exec -T dev bash -c 'export PATH=$PATH:/usr/local/go/bin; cd /workspaces/shiso/agent && CGO_ENABLED=0 go build -o /tmp/shiso-agent-helper-c1 ./cmd/shiso-agent-helper' || { echo "cannot build the helper"; exit 1; }
for os in debian ubuntu; do
  "${DC[@]}" exec -T dev cat /tmp/shiso-agent-helper-c1 | "${DC[@]}" exec -T -i "host-$os" bash -c 'cat > /usr/local/bin/shiso-agent-helper-c1; chmod 0755 /usr/local/bin/shiso-agent-helper-c1'
  host $os 'id shiso-agent >/dev/null 2>&1 || useradd --system --user-group --no-create-home --shell /usr/sbin/nologin shiso-agent
install -d -m 0750 -o root -g shiso-agent /run/shiso-agent-helper; which socat >/dev/null || { apt-get update -qq && apt-get install -y -qq socat >/dev/null; }'
  "${DC[@]}" exec -d -T "host-$os" bash -c "exec /usr/local/bin/shiso-agent-helper-c1 --config /etc/shiso-agent/helper.toml --socket $SOCK >/tmp/helper-c1.log 2>&1"
  for i in $(seq 20); do host $os "test -S $SOCK" >/dev/null 2>&1 && break; sleep 1; done
  has "$os: the helper is up" '"ok":true' "$(rpc $os '{"type":"helper.status"}')"
done

echo "--- host-debian: F1 and F2 (the default list plus the custom Odoo paths)"
host debian 'mkdir -p /opt/acme/custom/c1-big /opt/acme/custom/c1-escape && ln -sf /etc/shiso-agent /opt/acme/custom/c1-escape/link
cd /opt/acme/custom && for i in $(seq 4100); do : > "c1-big/f$i"; done'
r=$(rpc debian "$(ls_ /opt/acme/enterprise)")
has "dir.list the Enterprise add-on path: web_enterprise is a directory" '"name":"web_enterprise","type":"dir"' "$r"
has "dir.list the Enterprise add-on path: account_accountant is there" '"name":"account_accountant"' "$r"
r=$(rpc debian "$(ls_ /opt/acme/custom)")
has "dir.list the custom path: the module that duplicates an Enterprise name" '"name":"account_accountant","type":"dir"' "$r"
has "dir.list: an ordinary custom module" '"name":"acme_extras"' "$r"
has "dir.list: a symlink is a name of type symlink" '"name":"c1-escape","type":"dir"' "$r"
r=$(rpc debian "$(ls_ /var/lib/odoo19/filestore)")
has "dir.list the F2 filestore directory: three databases" '"count":3' "$r"
has "dir.list: beta_prod" '"name":"beta_prod","type":"dir"' "$r"
r=$(rpc debian "$(ls_ /etc/systemd/system)")
has "dir.list /etc/systemd/system: odoo18.service" '"name":"odoo18.service","type":"file"' "$r"
r=$(rpc debian "$(rd /opt/acme/odoo.conf | tr -d '\n')")
has "file.read the custom-path config of F1 (0640 odoo:odoo, read as root by the helper)" "db_name = acme_prod" "$(data_of <<<"$r")"
r=$(rpc debian "$(rd /opt/acme19/odoo/odoo/release.py)")
has "file.read release.py of F2: version_info 19" "version_info = (19, 0, 0" "$(data_of <<<"$r")"
r=$(rpc debian "$(ls_ /opt/acme/custom/c1-big)")
refused "dir.list a subdirectory the patterns do not cover (/opt/acme/custom/*  lists /opt/acme/custom only)" "$r" refused
host debian 'printf "%s\n" "allow_paths = [\"/opt/acme/custom/c1-big/*\"]" > /etc/shiso-agent/helper-c1.toml; chmod 0644 /etc/shiso-agent/helper-c1.toml; pkill -f shiso-agent-helper-c1; rm -f '$SOCK
"${DC[@]}" exec -d -T host-debian bash -c "exec /usr/local/bin/shiso-agent-helper-c1 --config /etc/shiso-agent/helper-c1.toml --socket $SOCK >/tmp/helper-c1.log 2>&1"
for i in $(seq 20); do host debian "test -S $SOCK" >/dev/null 2>&1 && break; sleep 1; done
r=$(rpc debian "$(ls_ /opt/acme/custom/c1-big)")
has "an oversize listing (4100 files): 4096 entries, count 4100, truncated" '"count":4100,"truncated":true' "$r"
n=$(grep -o '"name"' <<<"$r" | wc -l)
[ "$n" -eq 4096 ] && ok "the reply holds exactly 4096 entries" || bad "the reply holds $n entries"
host debian 'rm -f /etc/shiso-agent/helper-c1.toml; pkill -f shiso-agent-helper-c1; rm -f '$SOCK
"${DC[@]}" exec -d -T host-debian bash -c "exec /usr/local/bin/shiso-agent-helper-c1 --config /etc/shiso-agent/helper.toml --socket $SOCK >/tmp/helper-c1.log 2>&1"
for i in $(seq 20); do host debian "test -S $SOCK" >/dev/null 2>&1 && break; sleep 1; done
has "dir.list /opt/acme: listable, because /opt/acme/*.conf is a pattern (names only)" '"name":"odoo.conf","type":"file"' "$(rpc debian "$(ls_ /opt/acme)")"
for p in /opt /opt/acme/odoo /etc /etc/shiso-agent /root /var/lib/odoo19; do
  refused "dir.list outside the allow-list: $p" "$(rpc debian "$(ls_ $p)")" refused
done
refused "dir.list through a symlink that leaves the list: /opt/acme/custom/c1-escape/link" "$(rpc debian "$(ls_ /opt/acme/custom/c1-escape/link)")" refused
refused "dir.list traversal: /opt/acme/custom/../odoo.conf" "$(rpc debian "$(ls_ /opt/acme/custom/../custom)")" refused
refused "dir.list of a file" "$(rpc debian "$(ls_ /opt/acme/odoo.conf)")" refused
refused "dir.list relative path" "$(rpc debian "$(ls_ opt/acme/custom)")" refused
refused "dir.list with no path" "$(rpc debian '{"type":"dir.list"}')" refused
r=$(rpc debian '{"type":"systemd.list"}')
has "systemd.list: odoo18.service loaded, active, running" '"name":"odoo18.service","load":"loaded","active":"active","sub":"running"' "$r"
has "systemd.list: odoo19.service" '"name":"odoo19.service"' "$r"
lacks "systemd.list: nothing that is not a .service" '.socket"' "$r"
refused "systemd.list carrying a non-service unit name" "$(rpc debian '{"type":"systemd.list","unit":"ssh.socket"}')" refused
refused "systemd.list carrying a service name" "$(rpc debian '{"type":"systemd.list","unit":"ssh.service"}')" refused
refused "systemd.show of a non-service unit name" "$(rpc debian '{"type":"systemd.show","unit":"ssh.socket","properties":["Id"]}')" refused

echo "--- host-ubuntu: F5 and F6 (the default list only; Docker not reachable)"
refused "file.read the F5 config at its custom path /opt/shop/odoo.conf (a missing permission)" "$(rpc ubuntu "$(rd /opt/shop/odoo.conf)")" refused
r=$(rpc ubuntu "$(rd /etc/nginx/sites-enabled/shop.conf)")
has "file.read the Nginx site through its sites-enabled link" "server_name shop.example.test" "$(data_of <<<"$r")"
r=$(rpc ubuntu "$(rd /etc/letsencrypt/live/shop.example.test/cert.pem)")
has "file.read the certificate through its live link" "BEGIN CERTIFICATE" "$(data_of <<<"$r")"
refused "file.read privkey.pem (the live link)" "$(rpc ubuntu "$(rd /etc/letsencrypt/live/shop.example.test/privkey.pem)")" refused
refused "file.read privkey1.pem (the archive)" "$(rpc ubuntu "$(rd /etc/letsencrypt/archive/shop.example.test/privkey1.pem)")" refused
r=$(rpc ubuntu "$(ls_ /etc/nginx/sites-enabled)")
has "dir.list sites-enabled: shop.conf is a symlink" '"name":"shop.conf","type":"symlink"' "$r"
r=$(rpc ubuntu "$(ls_ /etc/letsencrypt/live/shop.example.test)")
has "dir.list a live directory: names only, cert.pem a symlink" '"name":"cert.pem","type":"symlink"' "$r"
refused "dir.list /etc/letsencrypt (no pattern makes it listable)" "$(rpc ubuntu "$(ls_ /etc/letsencrypt)")" refused
refused "dir.list /etc (/etc/crontab names one file and lists nothing)" "$(rpc ubuntu "$(ls_ /etc)")" refused
refused "file.read /home/deploy/odoo.conf (F6, supervisord from a home directory)" "$(rpc ubuntu "$(rd /home/deploy/odoo.conf)")" refused
refused "dir.list /etc/nginx/conf.d where it does not exist but is allowed" "$(rpc ubuntu "$(ls_ /etc/nginx/conf.d)")" not_found
r=$(rpc ubuntu '{"type":"docker.get","path":"/version"}')
refused "docker.get with no Docker socket (F6): unavailable" "$r" unavailable
r=$(rpc ubuntu '{"type":"systemd.list"}')
has "systemd.list on Ubuntu still answers (a partial inventory): odoo-shop.service" '"name":"odoo-shop.service"' "$r"

echo "=== $PASSES passed, $FAILS failed"
[ "$FAILS" -eq 0 ]
