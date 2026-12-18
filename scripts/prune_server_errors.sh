#!/bin/sh
# Delete old recorded server errors as the schema-owning role (shiso_migrate): the runtime role may
# only insert and read them (decision 0132). Same environment as migrate.sh.
# Usage:  scripts/prune_server_errors.sh [--days N] [--dry-run]
set -eu
: "${SHISO_MIGRATE_DB_PASSWORD:?SHISO_MIGRATE_DB_PASSWORD is not set}"
cd "$(dirname "$0")/.."
export SHISO_DB_USER=shiso_migrate SHISO_DB_PASSWORD="$SHISO_MIGRATE_DB_PASSWORD"
uv run python platform/manage.py prune_server_errors "$@"
