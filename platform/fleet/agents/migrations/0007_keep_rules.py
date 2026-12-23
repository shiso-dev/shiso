"""The keep rules of agent tasks and their results (decision 0182 point 3; base.audit 0005), and
the one change to a result that is not a delete: clearing an old output (decision 0170 10.6),
which the prune role does through a function, never with UPDATE on the table. A result finds its
operation through its task, so the runtime role may not move or remove a task."""

from django.db import migrations

FORWARD = r"""
CREATE FUNCTION shiso_keep_agent_task_result() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    IF session_user = 'shiso_prune' THEN
        PERFORM shiso_require_old_operation(
            (SELECT operation_id FROM agents_agenttask WHERE id = OLD.task_id), TG_TABLE_NAME,
            OLD.received_at);
    END IF;
    RETURN OLD;
END $$;

CREATE TRIGGER shiso_keep BEFORE DELETE ON agents_agenttask
    FOR EACH ROW EXECUTE FUNCTION shiso_keep_operation_child();
CREATE TRIGGER shiso_keep BEFORE DELETE ON agents_agenttaskresult
    FOR EACH ROW EXECUTE FUNCTION shiso_keep_agent_task_result();

CREATE FUNCTION shiso_prune_task_outputs(ids bigint[]) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE cleared integer;
BEGIN
    UPDATE agents_agenttaskresult SET output = NULL WHERE id = ANY(ids) AND output IS NOT NULL;
    GET DIAGNOSTICS cleared = ROW_COUNT;
    -- After the update, so that it sees every row the update did; a refusal undoes the update.
    IF session_user = 'shiso_prune' THEN
        PERFORM shiso_require_age(
            received_at, shiso_keep_days('fleet.task_output_retention_days', 1),
            'agents_agenttaskresult')
          FROM agents_agenttaskresult WHERE id = ANY(ids);
    END IF;
    RETURN cleared;
END $$;

REVOKE ALL ON FUNCTION shiso_keep_agent_task_result(), shiso_prune_task_outputs(bigint[])
    FROM PUBLIC;

CREATE TRIGGER shiso_fixed BEFORE UPDATE ON agents_agenttask FOR EACH ROW
    WHEN (session_user = 'shiso_app'
          AND (OLD.id, OLD.operation_id) IS DISTINCT FROM (NEW.id, NEW.operation_id))
    EXECUTE FUNCTION shiso_refuse_change();
DO $$ BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'shiso_app') THEN
        REVOKE DELETE, TRUNCATE ON agents_agenttask FROM shiso_app;
    END IF;
END $$;
"""

BACKWARD = """
DROP TRIGGER shiso_fixed ON agents_agenttask;
DROP TRIGGER shiso_keep ON agents_agenttask;
DROP TRIGGER shiso_keep ON agents_agenttaskresult;
SELECT shiso_prune_grants();
DROP FUNCTION shiso_prune_task_outputs(bigint[]), shiso_keep_agent_task_result();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("agents", "0006_operations_operation_status"),
        ("operations", "0010_keep_rules"),
    ]

    operations = [migrations.RunSQL(FORWARD, BACKWARD)]
