"""The runtime role adds and reads task results and samples; it does not change or remove them
(migrations agents.0001 and monitoring.0001). Stated again for a database where the role holds
more than that. The role script does the same on every run."""

from django.db import migrations

FORWARD = """
DO $$
DECLARE found record;
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'shiso_app') THEN
        FOR found IN
            SELECT oid::regclass AS name FROM pg_class
             WHERE oid IN ('agents_agenttaskresult'::regclass, 'monitoring_sample'::regclass,
                           'monitoring_sample_average'::regclass)
                OR oid IN (SELECT inhrelid FROM pg_inherits
                            WHERE inhparent IN ('monitoring_sample'::regclass,
                                                'monitoring_sample_average'::regclass))
        LOOP
            EXECUTE format('REVOKE UPDATE, DELETE, TRUNCATE ON %s FROM shiso_app', found.name);
        END LOOP;
    END IF;
END $$;
"""


class Migration(migrations.Migration):
    dependencies = [("monitoring", "0006_partition_functions"), ("agents", "0007_keep_rules")]

    operations = [migrations.RunSQL(FORWARD, migrations.RunSQL.noop)]
