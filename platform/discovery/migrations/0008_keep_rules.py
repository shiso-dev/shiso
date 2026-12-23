"""The keep rule of a scan (decision 0182 point 3; base.audit 0005), and the shorter period of a
scheduled re-scan (decision 0059): its operation and its audit rows go after
`discovery.rescan_retention_days`. A re-scan is an operation of the system actor with a `rescan:`
key (`discovery.retention.rescans`)."""

from django.db import migrations

from base.retention import KEEP_AT_LEAST_DAYS

FORWARD = r"""
CREATE OR REPLACE FUNCTION shiso_operation_days(principal bigint, idempotency_key text) RETURNS integer
LANGUAGE sql STABLE AS $$
    SELECT CASE WHEN idempotency_key LIKE 'rescan:%' AND shiso_is_system_actor(principal)
        THEN shiso_keep_days('discovery.rescan_retention_days', 1)
        ELSE shiso_keep_days('fleet.operation_retention_days', @LOWEST@) END
$$;

-- `least` skips a NULL. The targets are those of `Operation.audit_targets`.
CREATE OR REPLACE FUNCTION shiso_machine_audit_days(routine boolean, target_type text)
RETURNS integer LANGUAGE sql STABLE AS $$
    SELECT least(
        CASE WHEN routine THEN shiso_keep_days('base.system_audit_retention_days', 1) END,
        CASE WHEN target_type IN ('operations.operation', 'agents.agenttask', 'discovery.scan')
            THEN shiso_keep_days('discovery.rescan_retention_days', 1) END)
$$;

CREATE TRIGGER shiso_keep BEFORE DELETE ON discovery_scan
    FOR EACH ROW EXECUTE FUNCTION shiso_keep_operation_child();
""".replace("@LOWEST@", str(KEEP_AT_LEAST_DAYS))

BACKWARD = r"""
DROP TRIGGER shiso_keep ON discovery_scan;
SELECT shiso_prune_grants();
CREATE OR REPLACE FUNCTION shiso_machine_audit_days(routine boolean, target_type text)
RETURNS integer LANGUAGE sql STABLE AS $$
    SELECT CASE WHEN routine THEN shiso_keep_days('base.system_audit_retention_days', 1) END
$$;
CREATE OR REPLACE FUNCTION shiso_operation_days(principal bigint, idempotency_key text) RETURNS integer
LANGUAGE sql STABLE AS $$ SELECT shiso_keep_days('fleet.operation_retention_days', @LOWEST@) $$;
""".replace("@LOWEST@", str(KEEP_AT_LEAST_DAYS))


class Migration(migrations.Migration):
    dependencies = [
        ("discovery", "0007_drift_proposal_scan_nullable"),
        ("agents", "0007_keep_rules"),
    ]

    operations = [migrations.RunSQL(FORWARD, BACKWARD)]
