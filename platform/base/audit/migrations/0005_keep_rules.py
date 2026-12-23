"""Decision 0182 point 3 and 0181 point 16: the keep periods, enforced by the database.

A table `shiso_prune` may delete from has a BEFORE DELETE trigger `shiso_keep`, which raises for a
row still inside its keep period. `shiso_prune_grants()` gives that role SELECT and DELETE on
exactly those tables (while the trigger is on) and EXECUTE on the `shiso_prune_*` functions, and
takes everything else away; it runs after every migrate (`apps.py`) and from the role script, so the
role may be created before or after the migrations. A migration that drops a `shiso_keep` trigger
calls it too.

A keep period is the setting's value, else its default, never below the literal floor given here:
the runtime role can write the settings table, its `floor` column included. For the same reason it
may not change what else a rule goes by: here `accounts_externalid`, which says who the system actor
is; its writers (the data files, `apply_modules`) run as the schema owner. The rules read
`session_user`, which a SECURITY DEFINER function does not change.
"""

from django.db import migrations

from base.retention import KEEP_AT_LEAST_DAYS

# The runtime role's name for "too young" is the database's: now() less the period, with five
# minutes' grace for the clock of the application server that chose the rows.
FORWARD = r"""
CREATE FUNCTION shiso_keep_days(setting_key text, lowest integer) RETURNS integer
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE chosen text; fallback text;
BEGIN
    SELECT value, "default" INTO chosen, fallback
      FROM configuration_setting WHERE key = setting_key;
    IF chosen IS NULL OR chosen !~ '^[0-9]{1,6}$' THEN chosen := fallback; END IF;
    IF chosen IS NULL OR chosen !~ '^[0-9]{1,6}$' THEN
        RAISE EXCEPTION 'no keep period: setting % is missing', setting_key
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN greatest(chosen::integer, lowest);
END $$;

CREATE FUNCTION shiso_require_age(at timestamptz, days integer, what text) RETURNS void
LANGUAGE plpgsql STABLE AS $$
BEGIN
    IF at IS NULL OR at > now() - make_interval(days => days) + interval '5 minutes' THEN
        RAISE EXCEPTION 'a row of % is inside its keep period', what
            USING ERRCODE = 'insufficient_privilege';
    END IF;
END $$;

CREATE FUNCTION shiso_is_system_actor(account bigint) RETURNS boolean
LANGUAGE sql STABLE AS $$
    SELECT EXISTS (SELECT 1 FROM accounts_externalid
                    WHERE module = 'base' AND name = 'accounts_user_system'
                      AND res_id = account::text)
$$;

-- The shorter period of a row that no person wrote, or NULL when it has none. `routine`: the system
-- actor's, and no failure. A higher module that deletes such rows sooner replaces this.
CREATE FUNCTION shiso_machine_audit_days(routine boolean, target_type text) RETURNS integer
LANGUAGE sql STABLE AS $$
    SELECT CASE WHEN routine THEN shiso_keep_days('base.system_audit_retention_days', 1) END
$$;

CREATE FUNCTION shiso_keep_audit() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE by_system boolean; days integer;
BEGIN
    by_system := shiso_is_system_actor(OLD.actor_id);
    IF session_user = 'shiso_prune' THEN
        days := shiso_keep_days('base.audit_retention_days', @LOWEST@);
        IF (by_system OR OLD.actor_id IS NULL) AND OLD.action NOT LIKE 'retention.%' THEN
            days := least(days, shiso_machine_audit_days(
                by_system AND OLD.outcome <> 'failed', OLD.target_type));
        END IF;
    ELSIF NOT (by_system OR OLD.actor_id IS NULL) OR OLD.action LIKE 'retention.%' THEN
        days := @LOWEST@;  -- decision 0181 point 16: every role, the owner included
    END IF;
    IF days IS NOT NULL THEN
        PERFORM shiso_require_age(OLD.occurred_at, days, TG_TABLE_NAME);
    END IF;
    RETURN OLD;
END $$;

CREATE FUNCTION shiso_keep_server_error() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    IF session_user = 'shiso_prune' THEN
        PERFORM shiso_require_age(
            OLD.occurred_at, shiso_keep_days('base.error_retention_days', 1), TG_TABLE_NAME);
    END IF;
    RETURN OLD;
END $$;

CREATE TRIGGER shiso_keep BEFORE DELETE ON audit_auditevent
    FOR EACH ROW EXECUTE FUNCTION shiso_keep_audit();
CREATE TRIGGER shiso_keep BEFORE DELETE ON audit_servererror
    FOR EACH ROW EXECUTE FUNCTION shiso_keep_server_error();

CREATE FUNCTION shiso_prune_grants() RETURNS void
LANGUAGE plpgsql SET search_path = public, pg_temp AS $$
DECLARE found record;
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'shiso_prune') THEN RETURN; END IF;
    FOR found IN SELECT c.oid::regclass AS name FROM pg_class c, aclexplode(c.relacl) held
                  WHERE c.relnamespace = 'public'::regnamespace
                    AND held.grantee = 'shiso_prune'::regrole GROUP BY c.oid LOOP
        EXECUTE format('REVOKE ALL ON %s FROM shiso_prune', found.name);
    END LOOP;
    FOR found IN SELECT p.oid::regprocedure AS name FROM pg_proc p, aclexplode(p.proacl) held
                  WHERE p.pronamespace = 'public'::regnamespace
                    AND held.grantee = 'shiso_prune'::regrole GROUP BY p.oid LOOP
        EXECUTE format('REVOKE ALL ON FUNCTION %s FROM shiso_prune', found.name);
    END LOOP;
    FOR found IN SELECT c.oid::regclass AS name FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
                  WHERE t.tgname = 'shiso_keep' AND t.tgenabled IN ('O', 'A')
                    AND c.relnamespace = 'public'::regnamespace LOOP
        EXECUTE format('GRANT SELECT, DELETE ON %s TO shiso_prune', found.name);
    END LOOP;
    FOR found IN SELECT oid::regprocedure AS name FROM pg_proc
                  WHERE pronamespace = 'public'::regnamespace AND proname LIKE 'shiso\_prune\_%'
                    AND proname <> 'shiso_prune_grants' LOOP
        EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO shiso_prune', found.name);
    END LOOP;
END $$;

REVOKE ALL ON FUNCTION shiso_keep_days(text, integer), shiso_keep_audit(),
    shiso_keep_server_error(), shiso_prune_grants() FROM PUBLIC;

DO $$ BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'shiso_app') THEN
        REVOKE UPDATE, DELETE, TRUNCATE ON accounts_externalid FROM shiso_app;
    END IF;
END $$;
""".replace("@LOWEST@", str(KEEP_AT_LEAST_DAYS))

BACKWARD = """
DROP TRIGGER shiso_keep ON audit_auditevent;
DROP TRIGGER shiso_keep ON audit_servererror;
SELECT shiso_prune_grants();
DROP FUNCTION shiso_prune_grants(), shiso_keep_server_error(), shiso_keep_audit(),
    shiso_machine_audit_days(boolean, text), shiso_is_system_actor(bigint), shiso_require_age(timestamptz, integer, text),
    shiso_keep_days(text, integer);
"""


class Migration(migrations.Migration):
    dependencies = [
        ("audit", "0004_client_link_without_constraint"),
        ("accounts", "0020_externalid"),
        ("configuration", "__first__"),
    ]

    operations = [migrations.RunSQL(FORWARD, BACKWARD)]
