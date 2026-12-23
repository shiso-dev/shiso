#!/bin/sh
# Roles for the platform database `shiso_app`. Idempotent: safe to re-run (also rotates passwords).
#   shiso_migrate  owns the schema objects; used only by `migrate` (and by pytest, which creates test DBs)
#   shiso_app      runtime role: DML only, cannot create or alter anything
# The runtime password is SHISO_DB_PASSWORD (what the app connects with); the migrate one is
# SHISO_MIGRATE_DB_PASSWORD. libpq reads PGHOST/PGPORT/PGUSER/PGPASSWORD (see 01-databases.sh).
set -eu

export PGUSER="${PGUSER:-${POSTGRES_USER:?POSTGRES_USER or PGUSER must be set}}"
export PGPASSWORD="${PGPASSWORD:-${POSTGRES_PASSWORD:-}}"

psql -v ON_ERROR_STOP=1 -v mpw="$SHISO_MIGRATE_DB_PASSWORD" -v apw="$SHISO_DB_PASSWORD" \
     --dbname postgres <<'SQL'
SELECT 'CREATE ROLE shiso_migrate LOGIN'
 WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'shiso_migrate') \gexec
SELECT 'CREATE ROLE shiso_app LOGIN'
 WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'shiso_app') \gexec
ALTER ROLE shiso_migrate WITH LOGIN CREATEDB NOSUPERUSER NOCREATEROLE PASSWORD :'mpw';
ALTER ROLE shiso_app WITH LOGIN NOCREATEDB NOSUPERUSER NOCREATEROLE PASSWORD :'apw';
-- Limits on the runtime role only (DAT-6); a migration may run long but waits at most 5 s for a lock (DAT-16).
ALTER ROLE shiso_app SET statement_timeout = '30s';
ALTER ROLE shiso_app SET idle_in_transaction_session_timeout = '60s';
ALTER ROLE shiso_migrate SET lock_timeout = '5s';
ALTER DATABASE shiso_app OWNER TO shiso_migrate;
REVOKE CONNECT ON DATABASE shiso_app FROM PUBLIC;
GRANT CONNECT ON DATABASE shiso_app TO shiso_migrate, shiso_app;
SQL

psql -v ON_ERROR_STOP=1 --dbname shiso_app <<'SQL'
ALTER SCHEMA public OWNER TO shiso_migrate;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO shiso_app;

-- Objects created earlier by another role (e.g. a first migrate run as the superuser) move to the owner.
SELECT format('ALTER %s %I.%I OWNER TO shiso_migrate',
              CASE c.relkind WHEN 'S' THEN 'SEQUENCE' WHEN 'v' THEN 'VIEW' ELSE 'TABLE' END,
              n.nspname, c.relname)
  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'S')
   AND pg_get_userbyid(c.relowner) <> 'shiso_migrate'
   AND NOT EXISTS (SELECT FROM pg_depend d WHERE d.objid = c.oid AND d.deptype IN ('a', 'i')) \gexec

GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO shiso_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO shiso_app;
-- The audit log is append-only for the runtime role (re-applied here because the bulk GRANT above
-- would otherwise restore UPDATE/DELETE on a re-run; migration audit.0001 does the same).
SELECT 'REVOKE UPDATE, DELETE, TRUNCATE ON audit_auditevent FROM shiso_app'
 WHERE to_regclass('public.audit_auditevent') IS NOT NULL \gexec
-- Server errors are insert-and-select only for the runtime role (migration audit.0002 does the same).
SELECT 'REVOKE UPDATE, DELETE, TRUNCATE ON audit_servererror FROM shiso_app'
 WHERE to_regclass('public.audit_servererror') IS NOT NULL \gexec
-- Plan revisions are immutable for the runtime role (same reason; migration operations.0001 does the same).
SELECT 'REVOKE UPDATE, DELETE, TRUNCATE ON operations_planrevision FROM shiso_app'
 WHERE to_regclass('public.operations_planrevision') IS NOT NULL \gexec
ALTER DEFAULT PRIVILEGES FOR ROLE shiso_migrate IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO shiso_app;
ALTER DEFAULT PRIVILEGES FOR ROLE shiso_migrate IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO shiso_app;
SQL
