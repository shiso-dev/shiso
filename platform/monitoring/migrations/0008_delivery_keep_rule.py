"""The keep rule of the delivery log (decision 0182 point 3; base.audit 0005 says how): the prune
role may delete a line past `monitoring.delivery_retention_days`, whatever its state. The runtime
role sends from this table and deletes a line together with its channel or incident, so it keeps
UPDATE and DELETE, but may not change the date the rule goes by."""

from django.db import migrations

FORWARD = r"""
CREATE FUNCTION shiso_keep_delivery() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    IF session_user = 'shiso_prune' THEN
        PERFORM shiso_require_age(
            OLD.created_at, shiso_keep_days('monitoring.delivery_retention_days', 1), TG_TABLE_NAME);
    END IF;
    RETURN OLD;
END $$;

CREATE TRIGGER shiso_keep BEFORE DELETE ON monitoring_delivery
    FOR EACH ROW EXECUTE FUNCTION shiso_keep_delivery();

REVOKE ALL ON FUNCTION shiso_keep_delivery() FROM PUBLIC;

CREATE TRIGGER shiso_fixed BEFORE UPDATE ON monitoring_delivery FOR EACH ROW
    WHEN (session_user = 'shiso_app'
          AND (OLD.id, OLD.created_at) IS DISTINCT FROM (NEW.id, NEW.created_at))
    EXECUTE FUNCTION shiso_refuse_change();
"""

BACKWARD = """
DROP TRIGGER shiso_fixed ON monitoring_delivery;
DROP TRIGGER shiso_keep ON monitoring_delivery;
SELECT shiso_prune_grants();
DROP FUNCTION shiso_keep_delivery();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("monitoring", "0007_runtime_rights"),
        ("audit", "0005_keep_rules"),
        ("operations", "0010_keep_rules"),
    ]

    operations = [migrations.RunSQL(FORWARD, BACKWARD)]
