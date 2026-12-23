"""The keep rules of an operation and the rows under it (decisions 0182 point 3 and 0228; base.audit
0005 says how). A row under an operation may go when the operation is finished and both were made,
and the operation last touched, longer ago than its period: a year at least. Plans, approvals and
task results are judged by their own date too.

The rules go by the operation's id, principal, key and date of making. The runtime role writes
operations, so the database refuses it a change to those four, and to what ties an approval to its
operation, and the removal of either row. Who approved which plan is proof, so an approval's
approver, plan and digest stay as given too. The role may end an approval or bring its end nearer,
never take that back, nor change when and why it ended."""

from django.db import migrations

from base.retention import KEEP_AT_LEAST_DAYS

FORWARD = r"""
-- A higher module whose operations are kept for another period replaces this.
CREATE FUNCTION shiso_operation_days(principal bigint, idempotency_key text) RETURNS integer
LANGUAGE sql STABLE AS $$ SELECT shiso_keep_days('fleet.operation_retention_days', @LOWEST@) $$;

-- `made`: the row's own date, when it has one.
CREATE FUNCTION shiso_require_old_operation(
    operation uuid, what text, made timestamptz DEFAULT NULL) RETURNS void
LANGUAGE plpgsql STABLE AS $$
DECLARE found record;
BEGIN
    SELECT state, greatest(created_at, updated_at, made) AS at, principal_id, idempotency_key
      INTO found
      FROM operations_operation WHERE id = operation;
    IF found IS NULL OR found.state NOT IN ('succeeded', 'failed', 'canceled') THEN
        RAISE EXCEPTION 'a row of % is inside its keep period: its operation is not finished', what
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    PERFORM shiso_require_age(
        found.at, shiso_operation_days(found.principal_id, found.idempotency_key), what);
END $$;

CREATE FUNCTION shiso_keep_operation() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    IF session_user = 'shiso_prune' THEN
        PERFORM shiso_require_old_operation(OLD.id, TG_TABLE_NAME);
    END IF;
    RETURN OLD;
END $$;

CREATE FUNCTION shiso_keep_operation_child() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    IF session_user = 'shiso_prune' THEN
        PERFORM shiso_require_old_operation(OLD.operation_id, TG_TABLE_NAME);
    END IF;
    RETURN OLD;
END $$;

CREATE FUNCTION shiso_keep_planrevision() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    IF session_user = 'shiso_prune' THEN
        PERFORM shiso_require_old_operation(OLD.operation_id, TG_TABLE_NAME, OLD.created_at);
    END IF;
    RETURN OLD;
END $$;

CREATE FUNCTION shiso_keep_approval() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    IF session_user = 'shiso_prune' THEN
        PERFORM shiso_require_old_operation(OLD.operation_id, TG_TABLE_NAME, OLD.approved_at);
    END IF;
    RETURN OLD;
END $$;

CREATE FUNCTION shiso_refuse_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'the runtime role may not make this change to a row of %', TG_TABLE_NAME
        USING ERRCODE = 'insufficient_privilege';
END $$;

CREATE TRIGGER shiso_keep BEFORE DELETE ON operations_operation
    FOR EACH ROW EXECUTE FUNCTION shiso_keep_operation();
CREATE TRIGGER shiso_keep BEFORE DELETE ON operations_operationtarget
    FOR EACH ROW EXECUTE FUNCTION shiso_keep_operation_child();
CREATE TRIGGER shiso_keep BEFORE DELETE ON operations_planrevision
    FOR EACH ROW EXECUTE FUNCTION shiso_keep_planrevision();
CREATE TRIGGER shiso_keep BEFORE DELETE ON operations_approval
    FOR EACH ROW EXECUTE FUNCTION shiso_keep_approval();
CREATE TRIGGER shiso_keep BEFORE DELETE ON operations_outboxevent
    FOR EACH ROW EXECUTE FUNCTION shiso_keep_operation_child();
CREATE TRIGGER shiso_keep BEFORE DELETE ON operations_resourcelease
    FOR EACH ROW EXECUTE FUNCTION shiso_keep_operation_child();

REVOKE ALL ON FUNCTION shiso_keep_operation(), shiso_keep_operation_child(),
    shiso_keep_planrevision(), shiso_keep_approval() FROM PUBLIC;

CREATE TRIGGER shiso_fixed BEFORE UPDATE ON operations_operation FOR EACH ROW
    WHEN (session_user = 'shiso_app'
          AND (OLD.id, OLD.principal_id, OLD.idempotency_key, OLD.created_at)
              IS DISTINCT FROM (NEW.id, NEW.principal_id, NEW.idempotency_key, NEW.created_at))
    EXECUTE FUNCTION shiso_refuse_change();
CREATE TRIGGER shiso_fixed BEFORE UPDATE ON operations_approval FOR EACH ROW
    WHEN (session_user = 'shiso_app'
          AND ((OLD.id, OLD.operation_id, OLD.approved_at,
                OLD.approver_id, OLD.plan_revision_id, OLD.plan_digest)
               IS DISTINCT FROM (NEW.id, NEW.operation_id, NEW.approved_at,
                                 NEW.approver_id, NEW.plan_revision_id, NEW.plan_digest)
               OR NEW.expires_at > OLD.expires_at
               OR (OLD.invalidated_at IS NOT NULL
                   AND (OLD.invalidated_at, OLD.invalidation_reason)
                       IS DISTINCT FROM (NEW.invalidated_at, NEW.invalidation_reason))))
    EXECUTE FUNCTION shiso_refuse_change();
DO $$ BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'shiso_app') THEN
        REVOKE DELETE, TRUNCATE ON operations_operation, operations_approval FROM shiso_app;
    END IF;
END $$;
""".replace("@LOWEST@", str(KEEP_AT_LEAST_DAYS))

BACKWARD = """
DROP TRIGGER shiso_fixed ON operations_operation;
DROP TRIGGER shiso_fixed ON operations_approval;
DROP TRIGGER shiso_keep ON operations_operation;
DROP TRIGGER shiso_keep ON operations_operationtarget;
DROP TRIGGER shiso_keep ON operations_planrevision;
DROP TRIGGER shiso_keep ON operations_approval;
DROP TRIGGER shiso_keep ON operations_outboxevent;
DROP TRIGGER shiso_keep ON operations_resourcelease;
SELECT shiso_prune_grants();
DROP FUNCTION shiso_refuse_change(), shiso_keep_approval(), shiso_keep_planrevision(),
    shiso_keep_operation_child(), shiso_keep_operation(),
    shiso_require_old_operation(uuid, text, timestamptz), shiso_operation_days(bigint, text);
"""


class Migration(migrations.Migration):
    dependencies = [("operations", "0009_alter_operation_state"), ("audit", "0005_keep_rules")]

    operations = [migrations.RunSQL(FORWARD, BACKWARD)]
