#!/bin/sh
# Make, roll up and drop the sample partitions as the schema-owning role (shiso_migrate): creating
# and dropping a partition needs it, and the runtime role may only insert and select
# (decision 0170, point 10.2). Same environment as migrate.sh.
# Usage:  scripts/monitoring_partitions.sh [--now ISO_TIME] [--dry-run]
set -eu
: "${SHISO_MIGRATE_DB_PASSWORD:?SHISO_MIGRATE_DB_PASSWORD is not set}"
cd "$(dirname "$0")/.."
export SHISO_DB_USER=shiso_migrate SHISO_DB_PASSWORD="$SHISO_MIGRATE_DB_PASSWORD"
uv run python platform/manage.py monitoring_partitions "$@"
