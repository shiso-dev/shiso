#!/bin/sh
# Apply Django migrations as the schema-owning role (shiso_migrate). The runtime role cannot do DDL.
# Usage (inside the dev container):  scripts/migrate.sh [migrate args]
set -eu
: "${SHISO_MIGRATE_DB_PASSWORD:?SHISO_MIGRATE_DB_PASSWORD is not set}"
cd "$(dirname "$0")/.."
export SHISO_DB_USER=shiso_migrate SHISO_DB_PASSWORD="$SHISO_MIGRATE_DB_PASSWORD"
uv run python platform/manage.py migrate "$@"
uv run python platform/manage.py createcachetable  # shared cache (TOTP replay protection)
