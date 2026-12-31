#!/bin/sh
# Creates the Temporal role and the app/Temporal databases. Idempotent: safe to re-run.
# Runs on first start of an empty data directory (postgres entrypoint, local socket) and can be
# re-applied by hand or from CI over TCP: libpq reads PGHOST/PGPORT/PGUSER/PGPASSWORD.
set -eu

export PGUSER="${PGUSER:-${POSTGRES_USER:?POSTGRES_USER or PGUSER must be set}}"
export PGPASSWORD="${PGPASSWORD:-${POSTGRES_PASSWORD:-}}"

# \gexec runs each row of the result as a statement, so each CREATE happens only when missing.
# The password: see 02-shiso-roles.sh.
export TEMPORAL_DB_PASSWORD
psql -v ON_ERROR_STOP=1 -v tuser="$TEMPORAL_DB_USER" --dbname postgres <<'SQL'
SET log_min_error_statement = panic;
SET log_statement = 'none';
SET log_min_duration_statement = -1;
SET log_min_duration_sample = -1;
SET log_transaction_sample_rate = 0;
\getenv tpw TEMPORAL_DB_PASSWORD
SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', :'tuser', :'tpw')
 WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = :'tuser') \gexec
ALTER ROLE :"tuser" PASSWORD :'tpw';
SELECT 'CREATE DATABASE shiso_app'
 WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'shiso_app') \gexec
SELECT format('CREATE DATABASE %I OWNER %I', d, :'tuser')
  FROM unnest(ARRAY['temporal', 'temporal_visibility']) AS d
 WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = d) \gexec
SQL
