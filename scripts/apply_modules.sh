#!/bin/sh
# Apply the module changes the Modules screen recorded, as the schema-owning role (shiso_migrate).
# Stop the web process first and start it after: nothing here starts or restarts it.
# Usage (inside the dev container):  scripts/apply_modules.sh
set -eu
: "${SHISO_MIGRATE_DB_PASSWORD:?SHISO_MIGRATE_DB_PASSWORD is not set}"
: "${SHISO_BACKUP_DIR:?SHISO_BACKUP_DIR is not set (where the database backup goes)}"
cd "$(dirname "$0")/.."
export SHISO_DB_USER=shiso_migrate SHISO_DB_PASSWORD="$SHISO_MIGRATE_DB_PASSWORD"
export SHISO_LOAD_ADDONS=pending
uv run python platform/manage.py apply_modules "$@"
