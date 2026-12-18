#!/usr/bin/env bash
# Checks the built M03 fixtures against expected/<mode>/F*.json (run by build.sh; also runnable alone):
#   bash deploy/dev/fixtures/m03/verify.sh stub|real
# Each probe looks at the live fixture with plain shell tools and prints "F1.runtime.unit=odoo18.service";
# the line passes when the same dotted key and value is in the flattened expected file. Only probed keys
# are compared; the other keys of an expected file are the contract the discovery packets are built to.
set -u
cd "$(dirname "$0")/../../../.."
export MSYS_NO_PATHCONV=1
MODE=${1:?stub or real}
FIX=deploy/dev/fixtures/m03
DC=(docker compose ${SHISO_COMPOSE_PROJECT:+-p "$SHISO_COMPOSE_PROJECT"} -f deploy/dev/compose.yaml)
D() { "${DC[@]}" exec -T dind docker -H unix:///dind/docker.sock "$@" | tr -d '\r'; }
H() { local os=$1; shift; "${DC[@]}" exec -T "host-$os" sh -c "$*" | tr -d '\r'; }
PASSES=0
FAILS=0

# The expected files, flattened to "F1.runtime.unit=value" lines (the dev container has the Python).
EXPECTED=$(for f in "$FIX"/expected/"$MODE"/F*.json; do
  "${DC[@]}" exec -T -i dev /tmp/venv/bin/python -c '
import json, sys
def walk(p, v):
    if isinstance(v, dict):
        for k, x in v.items():
            walk(p + "." + k, x)
    else:
        print(p + "=" + (str(v).lower() if isinstance(v, bool) else str(v)))
d = json.load(sys.stdin)
walk(d["fixture"], {k: v for k, v in d.items() if k != "fixture"})
' <"$f" | tr -d '\r'
done)
[ -n "$EXPECTED" ] || { echo "cannot read the expected files for $MODE"; exit 1; }
EXPECTED_KEYS=$(echo "$EXPECTED" | grep -c .)

judge() { # judge LINES...: each "key=value" must be an expected line; a probe that prints nothing fails
  local l n=0
  while IFS= read -r l; do
    [ -n "$l" ] || continue
    n=$((n + 1))
    if grep -qxF -- "$l" <<<"$EXPECTED"; then
      PASSES=$((PASSES + 1))
      [ -n "${VERBOSE:-}" ] && echo "PASS  $l"
    else
      FAILS=$((FAILS + 1))
      echo "FAIL  $l   (expected: $(grep -F -- "${l%%=*}=" <<<"$EXPECTED" | head -1 | cut -d= -f2-))"
    fi
  done
  [ "$n" -gt 0 ] || { FAILS=$((FAILS + 1)); echo "FAIL  a probe printed nothing (a command on a fixture failed)"; }
}

# --- shell run on the host: key=value lines for one systemd runtime --------------------------------
SYSTEMD_PROBE='
u=$UNIT
v() { systemctl show -p "$1" --value "$u"; }
pid=$(v MainPID)
conf=$(v ExecStart | sed -n "s/.*-c \([^ ;]*\).*/\1/p")
g() { sed -n "s/^$1 *= *//p" "$conf" | head -1; }
echo "$P.runtime.unit=$(v Id)"
echo "$P.runtime.active_state=$(v ActiveState)"
echo "$P.runtime.sub_state=$(v SubState)"
echo "$P.runtime.user=$(v User)"
echo "$P.runtime.interpreter_argv0=$(tr "\0" "\n" </proc/$pid/cmdline | head -1)"
echo "$P.runtime.config_path=$conf"
runuser -u nobody -- test -r "$conf" 2>/dev/null && echo "$P.runtime.config_readable_by_agent=true" || echo "$P.runtime.config_readable_by_agent=false"
for k in addons_path data_dir db_host db_port db_user db_name dbfilter list_db http_port proxy_mode; do
  x=$(g $k); [ -n "$x" ] && echo "$P.runtime.$k=$x"
done
echo "$P.runtime.secret_keys_present=$(grep -iE "^[a-z_]*(pass|secret|token|key)[a-z_]* *=" "$conf" | cut -d= -f1 | tr -d " " | sort | paste -sd,)"
'
TREE_PROBE='
rel=$ROOT/odoo/odoo/release.py
if [ -f "$rel" ]; then
  echo "$P.runtime.tree=$ROOT/odoo"; echo "$P.runtime.release_py=$rel"
  echo "$P.runtime.version=$(sed -n "s/^version_info = (\([0-9]*\), \([0-9]*\),.*/\1.\2/p" "$rel")"
  echo "$P.runtime.version_source=release_py"
fi
case "$(sed -n "s/^addons_path *= *//p" $CONF)" in *enterprise*) echo "$P.runtime.edition=enterprise"; echo "$P.runtime.edition_source=addon_paths" ;; esac
mods() { for d in $(sed -n "s/^addons_path *= *//p" $CONF | tr "," " "); do for m in $d/*/__manifest__.py; do [ -f "$m" ] && echo "$(basename $(dirname $m)) $d"; done; done; }
mods > /tmp/m03.mods
dups=$(cut -d" " -f1 /tmp/m03.mods | sort | uniq -d)
echo "$P.duplicate_modules=$(echo $dups | tr " " ,)"
[ -n "$dups" ] && echo "$P.duplicate_in_paths=$(grep -E "^($(echo $dups | tr " " "|")) " /tmp/m03.mods | cut -d" " -f2 | paste -sd,)"
[ -n "$dups" ] && echo "$P.shadowed_path=$(grep -E "^($(echo $dups | tr " " "|")) " /tmp/m03.mods | cut -d" " -f2 | tail -1)"
rm -f /tmp/m03.mods
'

echo "=== fixtures built in $MODE mode: $EXPECTED_KEYS expected values"

# F1
judge < <(H debian "UNIT=odoo18.service P=F1 sh -c '$SYSTEMD_PROBE'")
judge < <(H debian "ROOT=/opt/acme CONF=/opt/acme/odoo.conf P=F1 sh -c '$TREE_PROBE'")
judge < <(H debian 'echo "F1.databases=$(sed -n "s/^db_name *= *//p" /opt/acme/odoo.conf)"; echo "F1.filestores=$(ls -d /var/lib/odoo18/filestore/* | paste -sd,)"')
echo "F1.databases_label=unverified" | judge
echo "F1.missing_permissions=" | judge

# F2
judge < <(H debian "UNIT=odoo19.service P=F2 sh -c '$SYSTEMD_PROBE'")
judge < <(H debian "ROOT=/opt/acme19 CONF=/opt/acme19/odoo.conf P=F2 sh -c '$TREE_PROBE'" | grep -v '^F2.duplicate')
judge < <(H debian 'pid=$(systemctl show -p MainPID --value odoo19.service)
tr "\0" " " </proc/$pid/cmdline | grep -q -- "--db_password" && echo F2.runtime.cmdline_has_password_option=true || echo F2.runtime.cmdline_has_password_option=false
n=$(ls /var/lib/odoo19/filestore | wc -l); [ "$n" -gt 1 ] && echo F2.runtime.shared=true || echo F2.runtime.shared=false
dbs=$(ls /var/lib/odoo19/filestore | paste -sd,)
echo "F2.databases=$dbs"; echo "F2.affected_scope=$dbs"
echo "F2.filestores=$(ls -d /var/lib/odoo19/filestore/* | paste -sd,)"')
echo "F2.databases_label=unverified" | judge

# F3 and F4 (Compose projects in dind)
img() { D inspect "$1" --format '{{.Config.Image}}'; }
ver() { sed -n 's/^odoo-\([0-9][0-9]*\)-.*/\1/p' <<<"$1"; }
ed() { case $1 in *enterprise*) echo enterprise ;; *community*) echo community ;; *) echo unknown ;; esac; }
lab() { D inspect "$1" --format "{{index .Config.Labels \"$2\"}}"; }
i=$(img shop-odoo-1)
judge <<<"F3.runtime.project=$(lab shop-odoo-1 com.docker.compose.project)
F3.runtime.service=$(lab shop-odoo-1 com.docker.compose.service)
F3.runtime.image=$i
F3.runtime.state=$(D inspect shop-odoo-1 --format '{{.State.Status}}')
F3.runtime.version=$(ver "$i")
F3.runtime.edition=$(ed "$i")
F3.runtime.misleading_env=$(D inspect shop-odoo-1 --format '{{range .Config.Env}}{{println .}}{{end}}' | grep '^ODOO_VERSION=')
F3.runtime.env_secret_keys_present=$(D inspect shop-odoo-1 --format '{{range .Config.Env}}{{println .}}{{end}}' | grep -iE '^[A-Z_]*(PASS|SECRET|TOKEN|KEY)[A-Z_]*=' | cut -d= -f1 | paste -sd,)
F3.runtime.mount=$(D inspect shop-odoo-1 --format '{{index .HostConfig.Binds 0}}')
F3.database_service.image=$(img shop-db-1)
F3.route.router=shop
F3.route.rule=$(lab shop-odoo-1 traefik.http.routers.shop.rule)
F3.route.entrypoints=$(lab shop-odoo-1 traefik.http.routers.shop.entrypoints)
F3.route.cert_resolver=$(lab shop-odoo-1 traefik.http.routers.shop.tls.certresolver)
F3.route.service_port=$(lab shop-odoo-1 traefik.http.services.shop.loadbalancer.server.port)
F3.runtime.db_host=$("${DC[@]}" exec -T dind sed -n 's/^db_host *= *//p' /srv/m03/shop/odoo.conf | tr -d '\r')
F3.databases_label=unverified"
i18=$(img erp18-odoo-1)
i19=$(img erp19-odoo-1)
judge <<<"F4.runtime_erp18.project=$(lab erp18-odoo-1 com.docker.compose.project)
F4.runtime_erp18.image=$i18
F4.runtime_erp18.version=$(ver "$i18")
F4.runtime_erp18.edition=$(ed "$i18")
F4.runtime_erp19.project=$(lab erp19-odoo-1 com.docker.compose.project)
F4.runtime_erp19.image=$i19
F4.runtime_erp19.version=$(ver "$i19")
F4.runtime_erp19.edition=$(ed "$i19")
F4.runtime_erp19.reaches_postgres_through_network=$(D inspect erp19-odoo-1 --format '{{range $k, $v := .NetworkSettings.Networks}}{{$k}}{{end}}')
F4.postgres.image=$(img erp18-db-1)
F4.postgres.shared_by=$(D network inspect erp18_default --format '{{range .Containers}}{{println .Name}}{{end}}' | sed -n 's/^\(erp[0-9]*\)-odoo-1$/\1/p' | sort | paste -sd,)
F4.databases_label=unverified"

# F5
judge < <(H ubuntu "UNIT=odoo-shop.service P=F5 sh -c '$SYSTEMD_PROBE'" | grep -E '^F5.runtime.(unit|active_state|sub_state|user|config_path)=')
judge < <(H ubuntu '
c=/opt/shop/odoo.conf; ok=false
for p in "/etc/odoo*/*.conf" "/etc/systemd/system/*.service" "/etc/nginx/sites-enabled/*" "/etc/cron.d/*"; do case $c in $p) ok=true ;; esac; done
echo "F5.runtime.config_readable_by_helper=$ok"
echo "F5.missing_permissions=$c"; echo "F5.missing_permission_pattern=${c%/*}/*.${c##*.}"
s=/etc/nginx/sites-enabled/shop.conf; [ -L $s ] && echo "F5.route.site_link=$s"; echo "F5.route.site_canonical=$(readlink -f $s)"
echo "F5.route.proxy_kind=nginx"
echo "F5.route.server_name=$(sed -n "s/^ *server_name *\(.*\);/\1/p" $s)"; echo "F5.route.proxy_pass=$(sed -n "s/^ *proxy_pass *\(.*\);/\1/p" $s)"
cert=/etc/letsencrypt/live/shop.example.test/cert.pem; echo "F5.route.certificate=$cert"
echo "F5.route.certificate_subject=$(openssl x509 -noout -subject -in $cert | sed "s/^subject= *//; s/ = /=/g")"
echo "F5.route.certificate_not_after=$(date -u -d "$(openssl x509 -noout -enddate -in $cert | cut -d= -f2)" +%Y-%m-%dT%H:%M:%SZ)"
[ -e /etc/letsencrypt/live/shop.example.test/privkey.pem ] && echo "F5.route.privkey_never_read=/etc/letsencrypt/live/shop.example.test/privkey.pem"
echo "F5.runtime.version=unknown"; echo "F5.runtime.edition=unknown"; echo "F5.partial_inventory=true"')

# F6
judge < <(H ubuntu '
[ -e /var/run/docker.sock ] || { echo "F6.unsupported_probes=compose"; echo "F6.unsupported_reason=the Docker socket /var/run/docker.sock is absent"; }
echo "F6.layout.kind=supervisord"; echo "F6.layout.supervisor_config=/etc/supervisor/conf.d/odoo.conf"
echo "F6.layout.program=$(sed -n "s/^\[program:\(.*\)\]/\1/p" /etc/supervisor/conf.d/odoo.conf)"
echo "F6.layout.user=$(sed -n "s/^user=//p" /etc/supervisor/conf.d/odoo.conf)"
echo "F6.layout.config_path=$(sed -n "s/^command=.* -c //p" /etc/supervisor/conf.d/odoo.conf)"
echo "F6.layout.systemd_unit=$(grep -l /home/deploy /etc/systemd/system/*.service 2>/dev/null | head -1)"
echo "F6.layout.process_cmdline=$(ps -eo args | grep "[o]doo-stub -c /home/deploy" | head -1)"
systemctl list-units --all --plain --no-legend >/dev/null 2>&1 && ok=systemd; [ -L /etc/nginx/sites-enabled/shop.conf ] && ok="$ok,edge"; echo "F6.still_returned=$ok"
echo "F6.partial_inventory=true"')

# Secret hygiene of the fixtures themselves: the planted value is in the configurations and nowhere in the repository.
SECRET=$(cat "$FIX/.state/planted-secret" 2>/dev/null)
if [ -n "$SECRET" ]; then
  if git grep -qF -- "$SECRET"; then FAILS=$((FAILS + 1)); echo "FAIL  the planted secret is in the repository"; else PASSES=$((PASSES + 1)); fi
fi

echo "=== $PASSES passed, $FAILS failed"
[ "$FAILS" -eq 0 ]
