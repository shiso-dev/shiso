#!/bin/sh
# For compose.yaml. SHISO reads a secret from a `_FILE` variable itself. Temporal, its schema tool
# and the role scripts cannot, so their file is read here and handed to that one process.
set -eu

secret() {
  value=$(cat "/run/secrets/$1")
  [ -n "$value" ] || { echo "start.sh: the secret $1 is empty" >&2; exit 1; }
  printf '%s' "$value"
}

case "$1" in
temporal)
  TEMPORAL_DB_PASSWORD=$(secret temporal_password)
  export TEMPORAL_DB_PASSWORD
  exec /etc/temporal/entrypoint.sh
  ;;
temporal-schema) # creates and upgrades, so it may run again
  SQL_PASSWORD=$(secret temporal_password)
  export SQL_PASSWORD
  for pair in temporal:temporal temporal_visibility:visibility; do
    tool="temporal-sql-tool --plugin postgres12 --endpoint postgres --port 5432 --user $TEMPORAL_DB_USER --db ${pair%%:*}"
    $tool setup-schema -v 0.0
    $tool update-schema -d "/etc/temporal/schema/postgresql/v12/${pair##*:}/versioned"
  done
  ;;
db-roles)
  POSTGRES_PASSWORD=$(secret postgres_password)
  TEMPORAL_DB_PASSWORD=$(secret temporal_password)
  SHISO_DB_PASSWORD=$(secret db_password)
  SHISO_MIGRATE_DB_PASSWORD=$(secret db_owner_password)
  SHISO_PRUNE_DB_PASSWORD=$(secret db_prune_password)
  export POSTGRES_PASSWORD TEMPORAL_DB_PASSWORD SHISO_DB_PASSWORD SHISO_MIGRATE_DB_PASSWORD SHISO_PRUNE_DB_PASSWORD
  sh /init/01-databases.sh
  exec sh /init/02-shiso-roles.sh
  ;;
health) # health COMMAND: the worker's own check; the third failure in a row ends the worker
  failed=$(cat /tmp/failed 2>/dev/null || echo 0)
  echo $((failed + 1)) >/tmp/failed # before the check, so that one Docker cuts off counts too
  if timeout 40 python manage.py "$2" --check; then
    rm /tmp/failed
    exit 0
  fi
  if [ "$failed" -ge 2 ]; then
    rm /tmp/failed
    worker=$(cat /proc/1/task/1/children) # of `init`; Docker starts the container again
    kill -TERM $worker
    sleep 20 # more than the worker's own time to finish
    kill -KILL $worker 2>/dev/null
  fi
  exit 1
  ;;
*)
  echo "start.sh: unknown: $1" >&2
  exit 2
  ;;
esac
