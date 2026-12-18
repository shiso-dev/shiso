#!/usr/bin/env bash
# Builds the M03 discovery fixtures F1 to F6 from scratch (decisions 0047 and 0048, packet C1).
#
#   bash deploy/dev/fixtures/m03/build.sh --stub    tiny local images and trees: what CI uses
#   bash deploy/dev/fixtures/m03/build.sh --real    the owner's Odoo 18 and 19 Enterprise images and trees
#
# Run from the repository root in Git Bash. It starts the dev stack's fixture hosts (compose profile
# `hosts`: dind, host-debian, host-ubuntu), removes what an earlier run built, lays the fixtures out,
# and ends with verify.sh, which compares the result with expected/<mode>/*.json.
#
# --real and the owner's Docker: the only things done to the Windows Docker daemon are
# `docker image inspect` and `docker save` of odoo-18-enterprise:latest and odoo-19-combine:latest,
# piped into `docker load` inside dind. Source trees are taken with `docker create` and `docker cp`
# inside dind (no container is started) and streamed into the fixture hosts; nothing lands on a
# Windows path. Enterprise code stays on the fixture hosts and in the dind volume. No owner container
# is started, stopped, changed or mounted, and the Windows Docker socket is mounted nowhere.
#
# The planted secret (a fresh random value per build) is in F1's and F2's configuration, F2's command
# line, F3's and F4's container environment, and F5's and F6's configuration. It is kept in
# .state/planted-secret (untracked) for the tests that search for it.
set -u
cd "$(dirname "$0")/../../../.."
export MSYS_NO_PATHCONV=1
MODE=${1:-}
case $MODE in --real | --stub) MODE=${MODE#--} ;; *) sed -n 2,6p "$0"; exit 2 ;; esac

FIX=deploy/dev/fixtures/m03
DC=(docker compose ${SHISO_COMPOSE_PROJECT:+-p "$SHISO_COMPOSE_PROJECT"} -f deploy/dev/compose.yaml)
D() { "${DC[@]}" exec -T dind docker -H unix:///dind/docker.sock "$@"; } # the dind daemon, never the Windows one
H() { local os=$1; shift; "${DC[@]}" exec -T "host-$os" sh -c "$*"; }    # a command as root on a fixture host
Hi() { local os=$1; shift; "${DC[@]}" exec -T -i "host-$os" sh -c "$*"; } # the same, with stdin
die() { echo "build: $*" >&2; exit 1; }
step() { echo "--- $*"; }

IMG18=odoo-18-enterprise:latest
IMG19=odoo-19-combine:latest

# The owner's containers on the Windows daemon (everything except this compose project's own) must be
# the same when the build ends: ID, name, image and state.
PROJECT=${SHISO_COMPOSE_PROJECT:-shiso-dev}
owner_containers() { docker ps -a --no-trunc --format '{{.ID}} {{.Names}} {{.Image}} {{.State}} {{.Label "com.docker.compose.project"}}' | grep -v " $PROJECT\$" | sort; }
OWNER_BEFORE=$(owner_containers)

step "fixture hosts and the dind sidecar"
"${DC[@]}" up -d >/dev/null 2>&1 || die "cannot start the dev stack"
"${DC[@]}" --profile hosts up -d --build dind host-debian host-ubuntu >/dev/null 2>&1 || die "cannot start the fixture hosts"
for os in debian ubuntu; do
  for i in $(seq 60); do
    s=$(H $os 'systemctl is-system-running 2>/dev/null' | tr -d '\r')
    [ "$s" = running ] || [ "$s" = degraded ] && break
    sleep 1
  done
  [ "$s" = running ] || [ "$s" = degraded ] || die "host-$os did not boot"
done

step "removing an earlier build"
for p in shop erp19 erp18; do
  [ -f "$FIX/files/dind/srv/m03/$p/compose.yaml" ] && "${DC[@]}" exec -T -e M03_SECRET=x dind docker -H unix:///dind/docker.sock compose -f "/srv/m03/$p/compose.yaml" down -v --remove-orphans >/dev/null 2>&1
done
"${DC[@]}" exec -T dind rm -rf /srv/m03
D rm -f m03-src18 m03-src19 >/dev/null 2>&1
H debian 'systemctl disable --now odoo18.service odoo19.service >/dev/null 2>&1; rm -rf /opt/acme /opt/acme19 /var/lib/odoo18 /var/lib/odoo19 /etc/systemd/system/odoo18.service /etc/systemd/system/odoo19.service /etc/shiso-agent/helper.toml /usr/local/bin/odoo-stub'
H ubuntu 'systemctl disable --now odoo-shop.service >/dev/null 2>&1; pkill -f supervisord; rm -rf /opt/shop /home/deploy /etc/nginx /etc/letsencrypt /etc/supervisor /etc/systemd/system/odoo-shop.service /usr/local/bin/odoo-stub /usr/local/bin/supervisord; ln -sf /dind/docker.sock /run/docker.sock; systemctl daemon-reload'
SECRET=$(od -An -tx1 -N16 /dev/urandom | tr -d ' \n')
mkdir -p "$FIX/.state"
printf '%s\n' "$SECRET" >"$FIX/.state/planted-secret"
echo "$MODE" >"$FIX/.state/mode"

step "images in dind ($MODE)"
stub_image() { # stub_image TAG ENV...: a busybox image that only carries a name, a label and the misleading variable
  local tag=$1
  shift
  printf 'FROM busybox:1.37\nLABEL shiso.fixture.stub=1\n%s\n' "$*" | D build -q -t "$tag" - >/dev/null || die "cannot build the stub image $tag"
}
is_stub() { [ "$(D image inspect "$1" --format '{{index .Config.Labels "shiso.fixture.stub"}}' 2>/dev/null | tr -d '\r')" = 1 ]; }
if [ "$MODE" = stub ]; then
  stub_image "$IMG18" 'ENV ODOO_VERSION=19.0 ODOO_RC=/etc/odoo/odoo.conf'
  stub_image "$IMG19" 'ENV ODOO_VERSION=19.0 ODOO_RC=/etc/odoo/odoo.conf'
else
  for img in $IMG18 $IMG19; do
    if D image inspect "$img" >/dev/null 2>&1 && ! is_stub "$img"; then echo "$img already in dind"; continue; fi
    docker image inspect "$img" >/dev/null 2>&1 || die "the owner image $img is not on this machine"
    echo "loading $img into dind (docker save | docker load; reads the image only)"
    docker save "$img" | D load >/dev/null || die "cannot load $img into dind"
  done
fi
stub_image postgres:16 'ENV PG_MAJOR=16' # a stand-in: only the name matters to discovery

step "source trees (F1: Odoo 18 at /opt/acme/odoo, F2: Odoo 19 at /opt/acme19/odoo)"
stub_tree() { # stub_tree OS ROOT MAJOR: a merged tree like the images', community and Enterprise addons together
  H "$1" "set -e; a=$2/odoo/odoo/addons; mkdir -p \$a
cat > $2/odoo/odoo/release.py <<'PY'
RELEASE_LEVELS = [ALPHA, BETA, RELEASE_CANDIDATE, FINAL] = ['alpha', 'beta', 'candidate', 'final']
version_info = ($3, 0, 0, FINAL, 0, '')
PY
for m in base sale account; do mkdir -p \$a/\$m; echo \"{'name': '\$m', 'license': 'LGPL-3'}\" > \$a/\$m/__manifest__.py; done
for m in web_enterprise account_accountant web_studio; do mkdir -p \$a/\$m; echo \"{'name': '\$m', 'license': 'OEEL-1'}\" > \$a/\$m/__manifest__.py; done"
}
real_tree() { # real_tree OS ROOT IMAGE NAME: docker create + docker cp inside dind, streamed into the host
  D create --name "$4" "$3" >/dev/null || die "cannot create $4"
  H "$1" "mkdir -p $2/odoo.tmp" && D cp "$4:/opt/odoo/odoo" - | Hi "$1" "tar -x --no-same-owner -C $2/odoo.tmp && mv $2/odoo.tmp/odoo $2/odoo.src && rmdir $2/odoo.tmp"
  D rm "$4" >/dev/null
  H "$1" "mkdir -p $2/odoo && mv $2/odoo.src $2/odoo/odoo"
}
split_enterprise() { # the images ship community and Enterprise merged: move the OEEL-1 modules to ROOT/enterprise
  H "$1" "set -e; cd $2/odoo/odoo/addons; mkdir -p $2/enterprise
grep -l OEEL-1 */__manifest__.py | cut -d/ -f1 | while read -r m; do mv \"\$m\" $2/enterprise/; done
chown -R root:root $2"
}
H debian 'mkdir -p /opt/acme /opt/acme19'
if [ "$MODE" = stub ]; then
  stub_tree debian /opt/acme 18
  stub_tree debian /opt/acme19 19
else
  real_tree debian /opt/acme "$IMG18" m03-src18
  real_tree debian /opt/acme19 "$IMG19" m03-src19
fi
split_enterprise debian /opt/acme
split_enterprise debian /opt/acme19

step "laying out the files"
put() { # put OS: the files/<os> tree onto the host, the secret filled in
  tar -C "$FIX/files/$1" --owner=0 --group=0 -cf - . | "${DC[@]}" exec -T -i "$([ "$1" = dind ] && echo dind || echo "host-$1")" tar -x --no-same-owner -C /
}
put debian
put ubuntu
put dind
fill() { "${DC[@]}" exec -T -e S="$SECRET" "$1" sh -c "grep -rl @@SECRET@@ $2 | xargs sed -i \"s/@@SECRET@@/\$S/g\""; }
fill host-debian '/opt/acme/odoo.conf /opt/acme19/odoo.conf /etc/systemd/system/odoo19.service'
fill host-ubuntu '/opt/shop/odoo.conf /home/deploy/odoo.conf'
fill dind '/srv/m03'

step "F1, F2: systemd runtimes, configurations and filestores on host-debian"
H debian "set -e
chmod 0755 /usr/local/bin/odoo-stub
chown odoo:odoo /opt/acme/odoo.conf /opt/acme19/odoo.conf; chmod 0640 /opt/acme/odoo.conf /opt/acme19/odoo.conf
for d in /var/lib/odoo18/filestore/acme_prod /var/lib/odoo19/filestore/acme_main /var/lib/odoo19/filestore/acme_staging /var/lib/odoo19/filestore/beta_prod; do
  install -d -o odoo -g odoo \$d/ab; echo fixture > \$d/ab/ab0123456789; chown odoo:odoo \$d/ab/ab0123456789
done
chown odoo:odoo /var/lib/odoo18 /var/lib/odoo19
mkdir -p /etc/shiso-agent"
# helper.toml: the installer's default list plus the operator's additions for the custom paths (kept by install.sh)
base=$(sed -n 's/^allow_paths = \[\(.*\)\]$/\1/p' platform/fleet/agents/scripts/install.sh)
extra='"/opt/acme/*.conf", "/opt/acme19/*.conf", "/opt/acme/odoo/odoo/release.py", "/opt/acme19/odoo/odoo/release.py", "/opt/acme/odoo/odoo/addons/*", "/opt/acme/enterprise/*", "/opt/acme/custom/*", "/opt/acme19/odoo/odoo/addons/*", "/opt/acme19/enterprise/*", "/var/lib/odoo18/filestore/*", "/var/lib/odoo19/filestore/*"'
printf '# F1 and F2 fixture: the installer default plus the custom Odoo paths, as an operator would add them\nallow_paths = [%s, %s]\ndocker_socket = "/var/run/docker.sock"\nagent_user = "shiso-agent"\n' "$base" "$extra" |
  Hi debian 'cat > /etc/shiso-agent/helper.toml; chown root:root /etc/shiso-agent/helper.toml; chmod 0644 /etc/shiso-agent/helper.toml'
H debian 'systemctl daemon-reload && systemctl enable --now odoo18.service odoo19.service >/dev/null 2>&1'

step "F5, F6: host-ubuntu (a configuration the helper may not read; supervisord from a home directory; no Docker)"
H ubuntu "set -e
chmod 0755 /usr/local/bin/odoo-stub /usr/local/bin/supervisord
id odoo >/dev/null 2>&1 || useradd --system --user-group --no-create-home --shell /usr/sbin/nologin odoo
id deploy >/dev/null 2>&1 || useradd --create-home --shell /bin/sh deploy
chown odoo:odoo /opt/shop/odoo.conf; chmod 0640 /opt/shop/odoo.conf
chown deploy:deploy /home/deploy/odoo.conf
mkdir -p /etc/nginx/sites-enabled /etc/letsencrypt/live/shop.example.test
ln -sf ../sites-available/shop.conf /etc/nginx/sites-enabled/shop.conf
for n in cert fullchain chain privkey; do ln -sf ../../archive/shop.example.test/\${n}1.pem /etc/letsencrypt/live/shop.example.test/\$n.pem; done
chmod 0700 /etc/letsencrypt/archive /etc/letsencrypt/live; chmod 0600 /etc/letsencrypt/archive/shop.example.test/privkey1.pem
rm -f /run/docker.sock
systemctl daemon-reload && systemctl enable --now odoo-shop.service >/dev/null 2>&1"
"${DC[@]}" exec -d -T host-ubuntu runuser -u deploy -- /usr/local/bin/supervisord

step "F3, F4: Compose projects in dind"
for p in shop erp18 erp19; do
  "${DC[@]}" exec -T -e M03_SECRET="$SECRET" dind docker -H unix:///dind/docker.sock compose -f "/srv/m03/$p/compose.yaml" up -d >/dev/null 2>&1 || die "compose up failed for $p"
done
D ps --format '{{.Names}}  {{.Image}}  {{.Status}}'

step "verify against expected/$MODE"
bash "$FIX/verify.sh" "$MODE"
rc=$?
if [ "$(owner_containers)" = "$OWNER_BEFORE" ]; then
  echo "PASS  the owner's $(grep -c . <<<"$OWNER_BEFORE") containers on the Windows daemon are unchanged (ID, name, image, state)"
else
  echo "FAIL  the containers on the Windows daemon changed during the build"; rc=1
fi
exit $rc
