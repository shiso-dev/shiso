#!/bin/sh
# Roles for the platform database `shiso_app`. Idempotent: safe to re-run (also rotates passwords).
#   shiso_migrate  owns the schema objects; used only by `migrate` (and by pytest, which creates test DBs)
#   shiso_app      runtime role: DML only, cannot create or alter anything
#   shiso_prune    deletes rows past their keep period from the tables that have one, nothing else
#                  (the database enforces it); used by the prune worker (decision 0182)
# The runtime password is SHISO_DB_PASSWORD (what the app connects with); the other two are
# SHISO_MIGRATE_DB_PASSWORD and SHISO_PRUNE_DB_PASSWORD. On an existing database, set the new
# password and run this script again. SHISO_PLATFORM_DB names another database (tests). libpq reads PGHOST/PGPORT/PGUSER/PGPASSWORD (see 01-databases.sh).
set -eu

export PGUSER="${PGUSER:-${POSTGRES_USER:?POSTGRES_USER or PGUSER must be set}}"
export PGPASSWORD="${PGPASSWORD:-${POSTGRES_PASSWORD:-}}"
db="${SHISO_PLATFORM_DB:-shiso_app}"
: "${SHISO_PRUNE_DB_PASSWORD:?add it to .env: the password of the role shiso_prune}"
export SHISO_DB_PASSWORD SHISO_MIGRATE_DB_PASSWORD SHISO_PRUNE_DB_PASSWORD

# psql reads the passwords from the environment, not from its arguments, which every local user can
# list; and the server does not log a statement that holds one, not even a failed one.
psql -v ON_ERROR_STOP=1 -v db="$db" --dbname postgres <<'SQL'
SET log_min_error_statement = panic;
SET log_statement = 'none';
SET log_min_duration_statement = -1;
SET log_min_duration_sample = -1;
SET log_transaction_sample_rate = 0;
\getenv mpw SHISO_MIGRATE_DB_PASSWORD
\getenv apw SHISO_DB_PASSWORD
\getenv ppw SHISO_PRUNE_DB_PASSWORD
SELECT 'CREATE ROLE shiso_migrate LOGIN'
 WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'shiso_migrate') \gexec
SELECT 'CREATE ROLE shiso_app LOGIN'
 WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'shiso_app') \gexec
SELECT 'CREATE ROLE shiso_prune LOGIN'
 WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'shiso_prune') \gexec
ALTER ROLE shiso_prune WITH LOGIN NOCREATEDB NOSUPERUSER NOCREATEROLE PASSWORD :'ppw';
ALTER ROLE shiso_prune SET lock_timeout = '5s';
ALTER ROLE shiso_migrate WITH LOGIN CREATEDB NOSUPERUSER NOCREATEROLE PASSWORD :'mpw';
ALTER ROLE shiso_app WITH LOGIN NOCREATEDB NOSUPERUSER NOCREATEROLE PASSWORD :'apw';
-- Limits on the runtime role only (DAT-6); a migration may run long but waits at most 5 s for a lock (DAT-16).
ALTER ROLE shiso_app SET statement_timeout = '30s';
ALTER ROLE shiso_app SET idle_in_transaction_session_timeout = '60s';
ALTER ROLE shiso_migrate SET lock_timeout = '5s';
ALTER DATABASE :"db" OWNER TO shiso_migrate;
REVOKE CONNECT ON DATABASE :"db" FROM PUBLIC;
GRANT CONNECT ON DATABASE :"db" TO shiso_migrate, shiso_app, shiso_prune;
SQL

# This part runs as the superuser in a database whose schema shiso_migrate owns: with this search
# path a name below means PostgreSQL's own function, never one of the same name in `public`.
# One transaction (-1, which needs -f): stopped half-way, it has changed nothing. It gives up on a
# table somebody holds for 5 s; run it again then.
psql -1 -v ON_ERROR_STOP=1 --dbname "$db" -f - <<'SQL'
SET search_path = pg_catalog;
SET lock_timeout = '5s';
ALTER SCHEMA public OWNER TO shiso_migrate;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO shiso_app, shiso_prune;

-- The runtime role gets its rights on a table when a migration creates it, through the default
-- rights at the end of this script; tables that exist keep the rights they have.
-- Objects created earlier by another role (e.g. a first migrate run as the superuser) move to the
-- owner and get the same rights here, since the default rights never applied to them.
SELECT format('ALTER %s %I.%I OWNER TO shiso_migrate',
              CASE c.relkind WHEN 'S' THEN 'SEQUENCE' WHEN 'v' THEN 'VIEW' ELSE 'TABLE' END,
              n.nspname, c.relname),
       format('GRANT %s ON %s %I.%I TO shiso_app',
              CASE c.relkind WHEN 'S' THEN 'USAGE, SELECT' ELSE 'SELECT, INSERT, UPDATE, DELETE' END,
              CASE c.relkind WHEN 'S' THEN 'SEQUENCE' ELSE 'TABLE' END, n.nspname, c.relname)
  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'S')
   AND pg_get_userbyid(c.relowner) <> 'shiso_migrate'
   -- the sequence of a column goes along with its table; a partition does not
   AND NOT (c.relkind = 'S'
            AND EXISTS (SELECT FROM pg_depend d
                         WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid
                           AND d.deptype IN ('a', 'i'))) \gexec
-- Functions too: the keep rules run with the rights of their owner.
SELECT format('ALTER ROUTINE %s OWNER TO shiso_migrate', p.oid::regprocedure)
  FROM pg_proc p
 WHERE p.pronamespace = 'public'::regnamespace AND p.proowner <> 'shiso_migrate'::regrole
   AND NOT EXISTS (SELECT FROM pg_depend d
                    WHERE d.classid = 'pg_proc'::regclass AND d.objid = p.oid AND d.deptype = 'e') \gexec

-- Rows of these tables are added and read, never changed or removed, by the runtime role (their
-- migrations say the same).
SELECT format('REVOKE UPDATE, DELETE, TRUNCATE ON %s FROM shiso_app', c.oid::regclass)
  FROM pg_class c
 WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p')
   AND (c.relname IN ('accounts_externalid', 'audit_auditevent', 'audit_servererror',
                      'operations_planrevision', 'agents_agenttaskresult',
                      'monitoring_sample', 'monitoring_sample_average')
        OR c.oid IN (SELECT inhrelid FROM pg_inherits
                      WHERE inhparent IN (to_regclass('public.monitoring_sample'),
                                          to_regclass('public.monitoring_sample_average')))) \gexec
-- Rows of these it changes, but never removes.
SELECT format('REVOKE DELETE, TRUNCATE ON %s FROM shiso_app', c.oid::regclass)
  FROM pg_class c
 WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p')
   AND c.relname IN ('operations_operation', 'operations_approval', 'agents_agenttask') \gexec
ALTER DEFAULT PRIVILEGES FOR ROLE shiso_migrate IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO shiso_app;
ALTER DEFAULT PRIVILEGES FOR ROLE shiso_migrate IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO shiso_app;
SQL

# What shiso_prune may do follows the keep rules in the database (also re-applied after migrate).
# The function belongs to the schema owner, so it runs as the schema owner, not as the superuser.
PGUSER=shiso_migrate PGPASSWORD="$SHISO_MIGRATE_DB_PASSWORD" \
  psql -v ON_ERROR_STOP=1 --dbname "$db" <<'SQL'
SELECT 'SELECT public.shiso_prune_grants()'
 WHERE to_regprocedure('public.shiso_prune_grants()') IS NOT NULL \gexec
SQL
