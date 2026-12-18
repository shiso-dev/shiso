#!/bin/sh
# Clear the output of agent task results past their retention as the schema-owning role (shiso_migrate): the runtime
# role may not delete them (decision 0170). Same environment as migrate.sh. The worker runs the
# same command on a schedule.
# Usage:  scripts/prune_task_outputs.sh [--days N] [--batch-size N] [--dry-run]
set -eu
: "${SHISO_MIGRATE_DB_PASSWORD:?SHISO_MIGRATE_DB_PASSWORD is not set}"
cd "$(dirname "$0")/.."
export SHISO_DB_USER=shiso_migrate SHISO_DB_PASSWORD="$SHISO_MIGRATE_DB_PASSWORD"
uv run python platform/manage.py prune_task_outputs "$@"
