#!/bin/sh
# Delete expired agent request nonces as the schema-owning role (shiso_migrate), like the other
# prune scripts. Same environment as migrate.sh. Run it every few minutes.
# Usage:  scripts/prune_agent_nonces.sh [--dry-run]
set -eu
: "${SHISO_MIGRATE_DB_PASSWORD:?SHISO_MIGRATE_DB_PASSWORD is not set}"
cd "$(dirname "$0")/.."
export SHISO_DB_USER=shiso_migrate SHISO_DB_PASSWORD="$SHISO_MIGRATE_DB_PASSWORD"
uv run python platform/manage.py prune_agent_nonces "$@"
