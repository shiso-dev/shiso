#!/bin/sh
# Delete old scheduled re-scan history as the schema-owning role (shiso_migrate): the runtime role
# may not delete agent task results or plan revisions (decision 0059). Same environment as migrate.sh.
# Usage:  scripts/prune_rescans.sh [--days N] [--batch-size N] [--dry-run]
set -eu
: "${SHISO_MIGRATE_DB_PASSWORD:?SHISO_MIGRATE_DB_PASSWORD is not set}"
cd "$(dirname "$0")/.."
export SHISO_DB_USER=shiso_migrate SHISO_DB_PASSWORD="$SHISO_MIGRATE_DB_PASSWORD"
uv run python platform/manage.py prune_rescans "$@"
