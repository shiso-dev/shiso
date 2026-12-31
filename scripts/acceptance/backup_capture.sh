#!/usr/bin/env bash
# Acceptance: the backup capture engine on real servers, in throwaway containers.
#
#   bash scripts/acceptance/backup_capture.sh pg [postgres image]   the engine on a small table set
#   bash scripts/acceptance/backup_capture.sh 17|18|19|20           the engine on a running Odoo, and before it
#                                                                   the facts that job run facts asks that Odoo,
#                                                                   and job run try's check of a whole and a broken release
#
# Needs Docker, and Go on the PATH (or BACKUP_CAPTURE_BIN, BACKUP_CAPTURE_FACTS_BIN and BACKUP_CAPTURE_TRY_BIN, test binaries
# built beforehand). Every container,
# volume and network it makes is named shiso-backup-capture-*, publishes no port and is removed at the end.
# The backup job gets no network and reads Odoo's files read-only, as its unit will have it.
set -euo pipefail
cd "$(dirname "$0")/../.."
export MSYS_NO_PATHCONV=1
what=${1:?usage: backup_capture.sh pg|17|18|19|20}
pg_image=${2:-postgres:16.15-bookworm}
name=${BACKUP_CAPTURE_NAME:-shiso-backup-capture}-$what-$$
cpus=(--cpuset-cpus "${BACKUP_CAPTURE_CPUSET:-0,1}") # all containers of a run share these two

here=$PWD
[ -z "${MSYSTEM:-}" ] || here=$(cygpath -m "$PWD") # Git Bash: Docker wants a Windows path
work=$(mktemp -d "$here/backup-capture.XXXXXX")
cleanup() {
  code=$?
  if [ "$code" != 0 ] && [ "$what" != pg ]; then docker logs --tail 40 "$name-odoo" 2>&1 || true; docker logs --tail 40 "$name-odoo2" 2>&1 || true; fi
  docker rm -f "$name-job" "$name-odoo" "$name-db" "$name-odoo2" "$name-db2" >/dev/null 2>&1 || true
  docker volume rm "$name-files" "$name-socket" "$name-files2" >/dev/null 2>&1 || true
  docker network rm "$name" >/dev/null 2>&1 || true
  rm -rf "$work"
  exit "$code"
}
trap cleanup EXIT

bin=${BACKUP_CAPTURE_BIN:-}
if [ -z "$bin" ]; then
  bin=$work/backup.test
  (cd agent && CGO_ENABLED=0 go test -c -tags realpg,realodoo -o "$bin" ./internal/jobs/backup)
fi

if [ "$what" = pg ]; then # an ordinary user, with a second group for the transfer-group test
  docker run --rm --name "$name-job" --network none "${cpus[@]}" --init --user 999:999 --group-add 4242 \
    --tmpfs /small:size=300m,mode=1777 --tmpfs /few:size=100m,nr_inodes=300,mode=1777 \
    -v "$bin:/backup.test:ro" --entrypoint /backup.test "$pg_image" -test.run '^TestPG' -test.timeout 25m
  exit
fi

image=odoo:$what.0
echo "== only the scheduled action reaches the file cleanup (every add-on in $image)"
callers=$(docker run --rm --name "$name-job" --network none "${cpus[@]}" --entrypoint bash "$image" -c '
  cd /usr/lib/python3/dist-packages/odoo &&
  grep -rnE "_gc_file_store|_run_vacuum_cleaner" --include="*.py" --include="*.xml" . | grep -v "/tests/" |
  sed -E "s/^([^:]+):[0-9]+: */\1 /; s/\(.*//" | sort -u')
expected=$(sort <<'LIST'
./addons/base/data/ir_cron_data.xml <field name="code">model._run_vacuum_cleaner
./addons/base/models/ir_attachment.py def _gc_file_store
./addons/base/models/ir_attachment.py def _gc_file_store_unsafe
./addons/base/models/ir_attachment.py self._gc_file_store_unsafe
./addons/base/models/ir_autovacuum.py def _run_vacuum_cleaner
LIST
)
# Odoo 20 names the function in one comment.
if ! diff <(printf '%s\n' "$expected" | LC_ALL=C sort) <(printf '%s\n' "$callers" | grep -v ' # ' | LC_ALL=C sort); then
  echo "Odoo $what calls the file cleanup somewhere new: the fence may not cover it. Look before you change this list."
  exit 1
fi

echo "== Odoo $what"
docker network create --internal "$name" >/dev/null
docker volume create "$name-files" >/dev/null
docker volume create "$name-socket" >/dev/null
# Odoo and the job share an ordinary role that owns the database, as on a real server.
database() {
  docker run -d --name "$1" --network "$name" "${cpus[@]}" -e POSTGRES_PASSWORD=postgres -v "$2" "$pg_image" >/dev/null
  until docker exec "$1" pg_isready -q -h 127.0.0.1 -U postgres; do sleep 1; done
  docker exec "$1" psql -q -U postgres -c "CREATE ROLE odoo LOGIN CREATEDB PASSWORD 'odoo'"
}
database "$name-db" "$name-socket:/var/run/postgresql"
# The image's own configuration moves Odoo's data folder. Without it Odoo takes its default one, below the
# home of its user (/var/lib/odoo), where most servers have it.
echo '[options]' >"$work/odoo.conf"
conf=(-v "$work/odoo.conf:/etc/odoo/odoo.conf:ro")
filestore=.local/share/Odoo/filestore
odoo=(--db_host "$name-db" --db_user odoo --db_password odoo -d capture --log-level=warn)
start=$SECONDS
docker run --rm --name "$name-odoo" --network "$name" "${cpus[@]}" "${conf[@]}" -v "$name-files:/var/lib/odoo" --entrypoint odoo "$image" \
  "${odoo[@]}" -i base --without-demo=True --stop-after-init
echo "database made in $((SECONDS - start)) s"
# job run facts in this Odoo: its own Python and odoo.conf, and nothing that can be written but /tmp.
echo "== Odoo $what answers the facts job"
facts=${BACKUP_CAPTURE_FACTS_BIN:-}
if [ -z "$facts" ]; then
  facts=$work/facts.test
  (cd agent && CGO_ENABLED=0 go test -c -tags realodoo -o "$facts" ./internal/jobs/deploy)
fi
# facts_job <db_host> [docker options]: the variables say what the test expects beside the version.
facts_job() {
  printf '[options]\ndb_host = %s\ndb_password = odoo\n' "$1" >"$work/facts.conf"
  shift
  docker run --rm --name "$name-job" --network "$name" "${cpus[@]}" --init --user odoo --read-only --tmpfs /tmp:mode=1777 \
    --cap-drop ALL --security-opt no-new-privileges -v "$facts:/facts.test:ro" -v "$work/facts.conf:/etc/odoo/odoo.conf:ro" \
    -v "$name-files:/var/lib/odoo:ro" -e FACTS_CONF=/etc/odoo/odoo.conf -e "FACTS_VERSION=$what" "$@" --entrypoint /facts.test "$image" \
    -test.run '^TestOdooFacts$' -test.v -test.timeout 5m
}
facts_job "$name-db"
# A role that may create no database cannot copy this one.
docker exec "$name-db" psql -q -U postgres -c "ALTER ROLE odoo NOCREATEDB"
facts_job "$name-db" -e FACTS_MAY_COPY=no
docker exec "$name-db" psql -q -U postgres -c "ALTER ROLE odoo CREATEDB"
# A database server elsewhere: the job has its address and asks no name server, so a name that nobody knows will do.
address=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$name-db")
facts_job db.invalid -e "FACTS_ADDRESS=$address"
# job run try, as Odoo's user. Its odoo.conf would hide the log and run workers and scheduled actions.
echo "== Odoo $what under the private check"
try=${BACKUP_CAPTURE_TRY_BIN:-}
if [ -z "$try" ]; then
  try=$work/try.test
  (cd agent && CGO_ENABLED=0 go test -c -tags realodoo -o "$try" ./internal/jobs/try)
fi
printf '[options]\ndb_host = %s\ndb_password = odoo\nlogfile = /tmp/odoo.log\nlog_level = critical\nworkers = 2\nmax_cron_threads = 2\npidfile = /nowhere/odoo.pid\n' \
  "$name-db" >"$work/try.conf"
docker run --rm --name "$name-job" --network "$name" "${cpus[@]}" --init --user odoo --read-only --tmpfs /tmp:mode=1777 \
  --cap-drop ALL --security-opt no-new-privileges -v "$try:/try.test:ro" -v "$work/try.conf:/etc/odoo/odoo.conf:ro" \
  -v "$name-files:/var/lib/odoo" -e TRY_CONF=/etc/odoo/odoo.conf -e "TRY_VERSION=$what" --entrypoint /try.test "$image" \
  -test.run '^TestOdooTry$' -test.v -test.timeout 20m
docker run -d --name "$name-odoo" --network "$name" "${cpus[@]}" "${conf[@]}" -v "$name-files:/var/lib/odoo" --entrypoint odoo "$image" \
  "${odoo[@]}" --max-cron-threads=1 --log-handler=odoo.addons.base.models.ir_attachment:INFO >/dev/null
docker exec -u 0 "$name-odoo" sh -c 'mkdir -m 777 /var/lib/odoo/capture'
docker cp scripts/acceptance/backup_capture_odoo.py "$name-odoo:/tmp/backup_capture_odoo.py" >/dev/null
docker exec -d -e BACKUP_CAPTURE_SHARED=/var/lib/odoo/capture "$name-odoo" sh -c "odoo shell ${odoo[*]} --no-http < /tmp/backup_capture_odoo.py > /var/lib/odoo/capture/shell.log 2>&1"
for _ in $(seq 180); do
  if docker exec "$name-odoo" test -e /var/lib/odoo/capture/ready; then break; fi
  sleep 1
done
docker exec "$name-odoo" test -e /var/lib/odoo/capture/ready || { docker exec "$name-odoo" tail -20 /var/lib/odoo/capture/shell.log; exit 1; }

# The job: Odoo's own user, no network, the filestore read-only, the database through its socket.
user=$(docker exec "$name-odoo" id -u odoo):$(docker exec "$name-odoo" id -g odoo)
printf 'root:x:0:0::/:/bin/sh\nodoo:x:%s::/tmp:/bin/sh\n' "$user" >"$work/passwd"
start=$SECONDS
docker run --rm --name "$name-job" --network none "${cpus[@]}" --init --user "$user" --read-only --tmpfs /tmp:mode=1777 --cap-drop ALL \
  --security-opt no-new-privileges -v "$bin:/backup.test:ro" -v "$work/passwd:/etc/passwd:ro" -v "$name-socket:/run/postgresql" \
  -v "$name-files:/run/shiso-job/data:ro" -v "$name-files:/shared" -e BACKUP_CAPTURE_SHARED=/shared/capture -e BACKUP_CAPTURE_DB=capture -e "BACKUP_CAPTURE_FILESTORE=$filestore" -e "BACKUP_CAPTURE_VERSION=$what.0" \
  --entrypoint /backup.test "$pg_image" -test.run '^TestOdoo' -test.v -test.timeout 10m
echo "tests took $((SECONDS - start)) s"

echo "== a new Odoo $what on that backup, with an empty PostgreSQL and an empty data folder"
start=$SECONDS
docker rm -f "$name-odoo" "$name-db" >/dev/null
docker volume create "$name-files2" >/dev/null
database "$name-db2" "$name-files:/from:ro"
docker exec "$name-db2" sh -c 'createdb -U odoo -T template0 capture && pg_restore -U odoo -d capture --exit-on-error /from/capture/backup/*-????????/database.dump'
docker run --rm --name "$name-odoo2" --network none -v "$name-files:/from:ro" -v "$name-files2:/var/lib/odoo" --entrypoint sh "$image" \
  -c "mkdir -p /var/lib/odoo/$filestore/capture && cp -r /from/capture/backup/*-????????/files/. /var/lib/odoo/$filestore/capture/"
odoo[1]=$name-db2
docker run -d --name "$name-odoo2" --network "$name" "${cpus[@]}" "${conf[@]}" -v "$name-files2:/var/lib/odoo" -v "$name-files:/from:ro" --entrypoint odoo "$image" \
  "${odoo[@]}" >/dev/null
login='import urllib.request as u; r = u.urlopen("http://127.0.0.1:8069/web/login?db=capture", timeout=60); assert r.status == 200 and b"password" in r.read(); print("the login page answers")'
for _ in $(seq 60); do
  if docker exec "$name-odoo2" python3 -c "$login" 2>"$work/login"; then break; fi
  sleep 1
done
docker exec "$name-odoo2" python3 -c "$login" >/dev/null
docker exec -i "$name-odoo2" odoo shell "${odoo[@]}" --no-http <scripts/acceptance/backup_capture_restored.py | tee "$work/read"
grep -q "^every attachment reads back" "$work/read"
if docker logs "$name-odoo2" 2>&1 | grep -E "FileNotFoundError|_read_file|CRITICAL"; then exit 1; fi
echo "restored and started in $((SECONDS - start)) s"
