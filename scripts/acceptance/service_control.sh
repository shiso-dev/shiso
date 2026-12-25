#!/usr/bin/env bash
# Service control end to end with a real Odoo: restart, stop and start through the API, the Temporal
# worker, the agent and its root helper, on containers and on a systemd unit.
#
#     SHISO_COMPOSE_PROJECT=shiso-svc bash scripts/acceptance/service_control.sh 17.0|20.0
#
# It starts a whole stack of its own (PostgreSQL, Temporal, the platform, one Debian host with systemd and
# a private Docker) from this checkout, and removes it at the end. It needs Docker, about 4 GB of free
# memory and 15 GB of disk. Its secrets are random and live only in a temporary file: no .env is read.
# Six Odoo services: `staging` and `production` with an environment each, `shared` with two, `unlisted`
# which the helper may not touch (all Compose services), and the systemd unit `sc-odoo.service`: the files
# of the same Odoo image under RootDirectory=, because Debian 12 has no Python new enough for Odoo 20.
set -u -o pipefail
cd "$(dirname "$0")/../.."
export MSYS_NO_PATHCONV=1
VERSION=${1:-}
case $VERSION in
  17.0) ODOO=odoo@sha256:8779f8157ddcc37b84014c94646073f46fd4ad776b7a5d95fc3b0dc73a24a8fa ;;
  20.0) ODOO=odoo@sha256:6db78f0b6876775dca62bd693b847e589b0c6b9c49ff5dea3a805c0f614d0655 ;;
  *) echo "usage: service_control.sh 17.0|20.0"; exit 1 ;;
esac
POSTGRES=postgres@sha256:081f1bc7bd5e143dbb6e487b710bbc27712cdcfaced4c071b8e47349aa1b4171
PROJECT=${SHISO_COMPOSE_PROJECT:?give a project name of your own, for example shiso-svc}
[ "$PROJECT" != shiso-dev ] || { echo "not in the dev stack's own project"; exit 1; }

WORK=$(mktemp -d)
HERE=$(cd "$WORK" && { pwd -W 2>/dev/null || pwd; }) # Docker on Windows wants C:/..., not /tmp/...
DC=(docker compose -p "$PROJECT" -f deploy/dev/compose.yaml -f "$HERE/own.yaml" --profile hosts)
PLATFORM=http://127.0.0.1:8000
PY=/tmp/venv/bin/python
# shellcheck source=scripts/acceptance/lib.sh
. scripts/acceptance/lib.sh

word() { openssl rand -hex 16; }
key() { openssl rand -base64 32 | tr '+/' '-_'; }
ODOO_PASSWORD=$(word)
APP_PASSWORD=$(word)
umask 077
cat >"$WORK/platform.env" <<EOF
POSTGRES_USER=postgres
POSTGRES_PASSWORD=$(word)
TEMPORAL_DB_USER=temporal
TEMPORAL_DB_PASSWORD=$(word)
SHISO_SECRET_KEY=$(word)$(word)
SHISO_ALLOWED_HOSTS=localhost,127.0.0.1
SHISO_DB_HOST=postgres
SHISO_DB_NAME=shiso_app
SHISO_DB_USER=shiso_app
SHISO_DB_PASSWORD=$APP_PASSWORD
SHISO_MIGRATE_DB_PASSWORD=$(word)
SHISO_PRUNE_DB_PASSWORD=$(word)
SHISO_TEMPORAL_ADDRESS=temporal:7233
SHISO_MFA_ENCRYPTION_KEY=$(key)
SHISO_VAULT_KEYS=$(key)
SHISO_IDEMPOTENCY_KEYS=$(key)
SHISO_DISCOVERY_SCHEDULE=0
EOF
# The code is copied into the platform's container (below), never mounted, so it is this checkout's.
cat >"$WORK/own.yaml" <<EOF
services:
  postgres: { env_file: !override ["$HERE/platform.env"] }
  temporal-schema: { env_file: !override ["$HERE/platform.env"] }
  temporal: { env_file: !override ["$HERE/platform.env"] }
  dev: { env_file: !override ["$HERE/platform.env"], volumes: !reset [], command: ["sleep", "infinity"] }
EOF

cleanup() {
  [ -z "${KEEP:-}" ] || { echo "kept: project $PROJECT, $WORK"; return; }
  "${DC[@]}" down -v --remove-orphans >/dev/null 2>&1
  docker image rm shiso-sc-odoo:test shiso-sc-postgres:test >/dev/null 2>&1
  rm -rf "$WORK"
  echo "stack removed"
}
trap cleanup EXIT
die() { echo "FAIL  $1"; tail -3 "$WORK/sc.log" 2>/dev/null; exit 1; }

D() { "${DC[@]}" exec -T dind docker -H unix:///dind/docker.sock "$@"; }
compose() { D compose -f /srv/sc/compose.yaml "$@"; }
sc() { dev "$PY scripts/acceptance/service_control_admin.py $*" 2>>"$WORK/sc.log" | tr -d '\r'; }
started() { D inspect -f '{{.State.StartedAt}}' "sc-$1-1" | tr -d '\r'; }
unit_started() { host debian 'systemctl show sc-odoo.service -P ExecMainStartTimestampMonotonic' | tr -d '\r'; }
login() { host debian "curl -s -o /dev/null -m 20 -w '%{http_code}' http://$1/web/login" | tr -d '\r'; }
answers() { [ "$(login "$1")" = 200 ]; }
differ() { if [ -n "$2" ] && [ -n "$3" ] && [ "$2" != "$3" ]; then ok "$1"; else bad "$1 ('$2', '$3')"; fi; }
has() { case $2 in *"$3"*) ok "$1" ;; *) bad "$1 (got '$2')" ;; esac; }
run() { # run VERB ENVIRONMENT: ask, wait; OP, ASKED (the state at the request) and OUT say how it went
  read -r OP ASKED < <(sc request "$1" "$2")
  OUT=$(sc wait "$OP")
  note "$1: $OUT"
}
done_at_once() { # it ran without an approval, and succeeded
  expect "$1: no approval was asked" "$ASKED" queued
  expect "$1: succeeded" "${OUT%%|*}" succeeded
}

echo "=== Service control with Odoo $VERSION, $(date -u +%FT%TZ)"
for image in "$ODOO" "$POSTGRES"; do
  for _ in 1 2 3; do docker image inspect "$image" >/dev/null 2>&1 && break; docker pull -q "$image" >/dev/null || sleep 20; done
  docker image inspect "$image" >/dev/null 2>&1 || die "cannot pull $image"
done
docker tag "$ODOO" shiso-sc-odoo:test && docker tag "$POSTGRES" shiso-sc-postgres:test
"${DC[@]}" up -d dev host-debian >"$WORK/up.log" 2>&1 || { tail -5 "$WORK/up.log"; die "cannot start the stack"; }
docker save shiso-sc-odoo:test shiso-sc-postgres:test | D load >"$WORK/load.log" 2>&1 & # gigabytes: beside the platform's own start
LOAD=$!

echo "--- the platform, from this checkout"
git ls-files -co --exclude-standard | grep -v '^\.env' | while IFS= read -r f; do [ -f "$f" ] && printf '%s\n' "$f"; done |
  tar -cf - -T - | "${DC[@]}" exec -T -u root dev sh -c 'tar -C /workspaces/shiso -xf - && chown -R dev /workspaces/shiso'
dev 'uv sync --locked && sh scripts/migrate.sh' >"$WORK/platform.log" 2>&1 || { tail -5 "$WORK/platform.log"; die "the platform is not ready"; }
build_agent >"$WORK/agent.log" 2>&1 || { tail -5 "$WORK/agent.log"; die "the agent does not build"; }
for program in "runserver 0.0.0.0:8000 --noreload" run_worker run_dispatcher; do
  "${DC[@]}" exec -d -T dev bash -c "cd /workspaces/shiso && exec $PY platform/manage.py $program >>/tmp/platform.log 2>&1"
done

echo "--- Odoo $VERSION in the private Docker, and as a unit on the host"
mkdir "$WORK/sc"
conf() { # conf FILE DB_HOST DATABASES
  mkdir -p "$(dirname "$1")"
  # http_interface: since Odoo 20 the default is 127.0.0.1, which nothing outside the container reaches.
  printf '[options]\nhttp_interface = 0.0.0.0\ndb_host = %s\ndb_port = 5432\ndb_user = odoo\ndb_password = %s\ndb_name = %s\nlist_db = False\nworkers = 0\nmax_cron_threads = 0\ndata_dir = /var/lib/odoo\n' "$2" "$ODOO_PASSWORD" "$3" >"$1"
  chmod 0644 "$1"
}
{
  printf 'name: sc\nservices:\n  db:\n    image: postgres:16\n    environment: { POSTGRES_USER: odoo, POSTGRES_PASSWORD: "%s", POSTGRES_DB: postgres }\n    ports: ["5432:5432"]\n' "$ODOO_PASSWORD"
  port=8069
  for s in staging production shared unlisted; do
    printf '  %s:\n    image: odoo:%s\n    ports: ["%s:8069"]\n    volumes: ["./%s/odoo.conf:/etc/odoo/odoo.conf:ro"]\n' "$s" "$VERSION" "$port" "$s"
    port=$((port + 1))
  done
} >"$WORK/sc/compose.yaml"
conf "$WORK/sc/staging/odoo.conf" db sc_staging
conf "$WORK/sc/production/odoo.conf" db sc_production
conf "$WORK/sc/shared/odoo.conf" db sc_shared_a,sc_shared_b
conf "$WORK/sc/unlisted/odoo.conf" db sc_unlisted
conf "$WORK/unit/odoo.conf" dind sc_unit
tar -C "$WORK" -cf - sc | "${DC[@]}" exec -T dind sh -c 'mkdir -p /srv && tar -C /srv -xf - && chmod -R go+rX /srv/sc'
tar -C "$WORK" -cf - sc unit | "${DC[@]}" exec -T host-debian sh -c 'mkdir -p /srv && tar -C /srv -xf - && mv /srv/unit /etc/odoo-unit && chmod -R go+rX /srv/sc /etc/odoo-unit'
wait "$LOAD" || { tail -3 "$WORK/load.log"; die "cannot load the images"; }
D tag shiso-sc-odoo:test "odoo:$VERSION" && D tag shiso-sc-postgres:test postgres:16
compose up -d db >/dev/null 2>&1
wait_for 60 compose exec -T db pg_isready -h 127.0.0.1 -U odoo || die "Odoo's PostgreSQL does not start"
compose run --rm -T --no-deps staging odoo -d sc_template -i base --stop-after-init --without-demo=all >"$WORK/init.log" 2>&1 || { tail -5 "$WORK/init.log"; die "Odoo cannot make a database"; }
for db in staging production shared_a shared_b unlisted unit; do
  compose exec -T db createdb -U odoo -T sc_template "sc_$db" || die "cannot copy the database"
done
compose up -d >/dev/null 2>&1 || die "the Odoo containers do not start"
# Through the volume the two containers share (a pipe through the client is very slow on Windows), without
# the large parts a login page does not need.
D run --rm -u root -v /dind:/shared --entrypoint tar "odoo:$VERSION" -C / --one-file-system -cf /shared/files.tar \
  --exclude=./shared --exclude=./usr/share/fonts --exclude=./usr/share/doc --exclude=./usr/share/locale \
  --exclude=./usr/lib/node_modules --exclude='*/i18n' --exclude='*/addons/l10n_*' . &&
  host debian 'mkdir /opt/odoo-root && tar -C /opt/odoo-root -xf /dind/files.tar && rm /dind/files.tar' || die "cannot copy Odoo's files"
OWNER=$(host debian "awk -F: '\$1==\"odoo\"{print \$3\" \"\$4}' /opt/odoo-root/etc/passwd" | tr -d '\r')
host debian "mkdir -p /opt/odoo-root/var/lib/odoo && chown -R ${OWNER/ /:} /opt/odoo-root/var/lib/odoo" # a volume in the image
host debian 'cat > /etc/systemd/system/sc-odoo.service; systemctl daemon-reload; systemctl start sc-odoo.service' <<EOF
[Unit]
Description=Odoo $VERSION from the files of its image
[Service]
RootDirectory=/opt/odoo-root
MountAPIVFS=yes
BindReadOnlyPaths=/etc/odoo-unit /etc/resolv.conf /etc/hosts
User=${OWNER% *}
Group=${OWNER#* }
Environment=HOME=/var/lib/odoo
ExecStart=/usr/bin/odoo -c /etc/odoo-unit/odoo.conf
EOF
declare -A URL=([staging]=dind:8069 [production]=dind:8070 [unlisted]=dind:8072 [unit]=127.0.0.1:8069)
for s in "${!URL[@]}"; do
  wait_for 120 answers "${URL[$s]}" || { compose logs --tail 5 "$s" 2>/dev/null; host debian 'journalctl -u sc-odoo -n 5 --no-pager'; die "Odoo ($s) does not answer"; }
done

echo "--- the agent, by the documented one-liner"
wait_for 90 host debian "curl -fsS $PLATFORM/healthz" || { dev 'tail -20 /tmp/platform.log'; die "the platform does not answer"; }
read -r HOST TOKEN < <(sc new-host)
out=$(install_line debian "$TOKEN") || { note "$out"; die "the installer failed"; }
TOKEN=
helper_config() {
  cat <<'EOF'
allow_paths = ["/etc/odoo*/*.conf", "/etc/systemd/system/*.service", "/srv/sc/*/odoo.conf"]
allow_units = ["sc-odoo.service"]
allow_containers = ["sc-staging-1", "sc-production-1", "sc-shared-1"]
EOF
}
helper_config | host debian 'cat > /etc/shiso-agent/helper.toml; systemctl restart shiso-agent-helper'
wait_for 30 host debian 'runuser -u shiso-agent -- shiso-agent helper-status' || die "the helper does not answer"
expect "the first scan" "$(sc scan "$HOST")" succeeded
declare -A ENV=()
while IFS='=' read -r name id; do [ -n "$id" ] && ENV[${name#sc_}]=$id; done < <(
  sc adopt "$HOST" sc_staging=staging sc_production=production sc_shared_a=staging sc_shared_b=staging sc_unlisted=staging sc_unit=staging)
[ "${#ENV[@]}" = 6 ] || die "the databases were not found or not adopted (${!ENV[*]})"
expect "a scan after the adoption" "$(sc scan "$HOST")" succeeded
for s in staging production unlisted unit; do echo "e${ENV[$s]} http http://${URL[$s]}/web/login"; done |
  host debian 'cat > /etc/shiso-agent/probe-targets; chmod 0644 /etc/shiso-agent/probe-targets'
RULES=$(host debian 'cat /etc/shiso-agent/helper.toml /etc/shiso-agent/probe-targets | sha256sum')
DB_STARTED="$(started db) $(compose exec -T db psql -U odoo -d postgres -Atc 'select pg_postmaster_start_time()')"

echo
echo "=== E1. Restart staging"
for s in staging unit; do
  [ $s = unit ] && now=unit_started || now="started staging"
  before=$($now)
  run restart "${ENV[$s]}"
  done_at_once "$s restart"
  has "$s: Odoo answered before it was called done" "$OUT" "Odoo answers"
  differ "$s: a new start time" "$before" "$($now)"
  expect "$s: /web/login" "$(login "${URL[$s]}")" 200
done

echo
echo "=== E2. Stop staging, two scans, start"
declare -A NAME=([staging]=sc/staging [unit]=sc-odoo.service)
for s in staging unit; do
  run stop "${ENV[$s]}"
  done_at_once "$s stop"
  expect "$s: does not answer" "$(login "${URL[$s]}")" 000
  expect "$s: shown at once" "$(sc shown "$HOST" "${NAME[$s]}")" stopped
done
expect "scan 1" "$(sc scan "$HOST")" succeeded
expect "scan 2" "$(sc scan "$HOST")" succeeded
for s in staging unit; do
  expect "$s: still shown as stopped" "$(sc shown "$HOST" "${NAME[$s]}")" stopped
  run start "${ENV[$s]}"
  done_at_once "$s start"
  expect "$s: /web/login" "$(login "${URL[$s]}")" 200
done

echo
echo "=== E3. Restart production"
before=$(started production)
read -r OP ASKED < <(sc request restart "${ENV[production]}")
expect "it waits for an approval" "$ASKED" waiting_for_approval
sleep 5
expect "and nothing happened yet" "$(started production)" "$before"
expect "approved with a fresh code" "$(sc approve "$OP")" queued
OUT=$(sc wait "$OP")
note "restart: $OUT"
expect "it ran" "${OUT%%|*}" succeeded
differ "a new start time" "$before" "$(started production)"
expect "/web/login" "$(login "${URL[production]}")" 200

echo
echo "=== E4. A recreated container, then restart"
old=$(D inspect -f '{{.Id}}' sc-staging-1)
compose up -d --force-recreate staging >/dev/null 2>&1
new=$(D inspect -f '{{.Id}}' sc-staging-1)
differ "it is another container" "$old" "$new"
before=$(started staging)
run restart "${ENV[staging]}"
done_at_once "restart"
differ "the new container was restarted" "$before" "$(started staging)"
expect "and it is still the same one" "$(D inspect -f '{{.Id}}' sc-staging-1)" "$new"
expect "no file on the server was edited" "$(host debian 'cat /etc/shiso-agent/helper.toml /etc/shiso-agent/probe-targets | sha256sum')" "$RULES"

echo
echo "=== E5. Stop in SHISO, start by hand"
run stop "${ENV[staging]}"
done_at_once "stop"
compose up -d staging >/dev/null 2>&1
expect "scan" "$(sc scan "$HOST")" succeeded
expect "the scan shows it running" "$(sc shown "$HOST" sc/staging)" running

echo
echo "=== E6. A broken configuration: one Odoo cannot start, one starts and answers nowhere useful"
wait_for 60 answers "${URL[staging]}"
"${DC[@]}" exec -T dind sed -i 's/^db_port = .*/db_port = 1/' /srv/sc/staging/odoo.conf
run restart "${ENV[staging]}"
expect "container: failed, not a false success" "${OUT%%|*}" failed
has "container: the reason" "$OUT" "it did not start; its state is exited"
expect "container: the page shows the real state at once" "$(sc shown "$HOST" sc/staging)" stopped
"${DC[@]}" exec -T dind sed -i 's/^db_port = .*/db_port = 5432/' /srv/sc/staging/odoo.conf
run start "${ENV[staging]}"
done_at_once "container: started again with the right configuration"
host debian "echo 'http_port = 8099' >> /etc/odoo-unit/odoo.conf"
run restart "${ENV[unit]}"
expect "unit: failed, not a false success" "${OUT%%|*}" failed
has "unit: the reason" "$OUT" "it runs, but Odoo did not answer in 120 s"
expect "unit: the page shows the real state at once" "$(sc shown "$HOST" sc-odoo.service)" running
host debian "sed -i '/^http_port/d' /etc/odoo-unit/odoo.conf"
run restart "${ENV[unit]}"
done_at_once "unit: restarted with the right configuration"

echo
echo "=== E7. The shared Odoo"
before=$(started shared)
for verb in restart stop; do
  out=$(sc request $verb "${ENV[shared_a]}")
  note "$out"
  has "$verb is refused" "$out" "refused"
  has "$verb: the list names both environments" "$out" "sc_shared_a / sc_shared_a (Client sc_shared_a), sc_shared_b / sc_shared_b (Client sc_shared_b)"
done
expect "it was not touched" "$(started shared) $(D inspect -f '{{.State.Running}}' sc-shared-1 | tr -d '\r')" "$before true"

echo
echo "=== E9. A container that is not on the helper's list"
before=$(started unlisted)
run stop "${ENV[unlisted]}"
expect "failed" "${OUT%%|*}" failed
has "the helper refused it" "$OUT" "refused"
expect "it was not touched" "$(started unlisted) $(login "${URL[unlisted]}")" "$before 200"
expect "and is shown as running" "$(sc shown "$HOST" sc/unlisted)" running

echo
echo "=== E10. The agent is killed between the action and its result"
helped() { host debian 'journalctl -u shiso-agent-helper --no-pager -o cat | grep -c "type=docker.restart .*outcome=ok"' | tr -d '\r'; }
before=$(started staging)
count=$(helped)
read -r OP ASKED < <(sc request restart "${ENV[staging]}")
acted() { [ "$(started staging)" != "$before" ]; }
wait_for 120 acted || bad "the restart never happened"
host debian 'systemctl kill -s KILL shiso-agent.service'
after=$(started staging)
OUT=$(sc wait "$OP")
note "restart: $OUT"
expect "it needs attention, it is no success" "${OUT%%|*}" needs_attention
expect "the helper acted once" "$(($(helped) - count))" 1
expect "one restart, never two" "$(started staging)" "$after"
expect "the page does not go on showing the old state" "$(sc shown "$HOST" sc/staging)" unknown
wait_for 60 host debian 'systemctl is-active shiso-agent.service'
expect "scan" "$(sc scan "$HOST")" succeeded
expect "the next scan shows the state" "$(sc shown "$HOST" sc/staging)" running

echo
echo "=== E8. PostgreSQL was never restarted"
expect "its start time" "$(started db) $(compose exec -T db psql -U odoo -d postgres -Atc 'select pg_postmaster_start_time()')" "$DB_STARTED"

echo
echo "=== Odoo $VERSION: $PASSES passed, $FAILS failed"
[ "$FAILS" -eq 0 ]
