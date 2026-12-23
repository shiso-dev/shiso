"""Making and dropping a sample partition without the schema owner's password (decision 0182
point 3): two functions the prune role may run. A monthly partition starts with its month. The role
may not make one more than three months ahead, a daily one of a past day (yesterday, for a run over
midnight), or a monthly one older than the longest retention (averaging a late day needs its month),
nor drop one younger than the retention setting of its table."""

from django.db import migrations

FORWARD = r"""
CREATE FUNCTION shiso_prune_create_partition(parent text, start date) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE monthly boolean; part text; upper_bound date;
BEGIN
    IF parent NOT IN ('monitoring_sample', 'monitoring_sample_average') THEN
        RAISE EXCEPTION '% is not a sample table', parent;
    END IF;
    monthly := parent = 'monitoring_sample_average';
    IF monthly THEN start := date_trunc('month', start); END IF;
    IF session_user = 'shiso_prune'
        AND start > (now() AT TIME ZONE 'UTC')::date + interval '3 months' THEN
        RAISE EXCEPTION 'a partition of % that starts on % is too far ahead', parent, start
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF session_user = 'shiso_prune' AND start < (now() AT TIME ZONE 'UTC')::date
        - (CASE WHEN monthly THEN interval '10 years 1 month' ELSE interval '1 day' END) THEN
        RAISE EXCEPTION 'a partition of % that starts on % is too far back', parent, start
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    part := parent || '_p' || to_char(start, CASE WHEN monthly THEN 'YYYYMM' ELSE 'YYYYMMDD' END);
    upper_bound := (start + CASE WHEN monthly THEN interval '1 month' ELSE interval '1 day' END)::date;
    EXECUTE format('CREATE TABLE %I PARTITION OF %I FOR VALUES FROM (%L) TO (%L)',
        part, parent, start || ' 00:00:00+00', upper_bound || ' 00:00:00+00');
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'shiso_app') THEN
        EXECUTE format('REVOKE ALL ON %I FROM shiso_app', part);
        EXECUTE format('GRANT SELECT, INSERT ON %I TO shiso_app', part);
    END IF;
END $$;

CREATE FUNCTION shiso_prune_drop_partition(part text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE parent text; stamp text; upper_bound date; days integer;
BEGIN
    SELECT p.relname INTO parent
      FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid
      JOIN pg_class p ON p.oid = i.inhparent
     WHERE c.relname = part AND c.relnamespace = 'public'::regnamespace
       AND p.relname IN ('monitoring_sample', 'monitoring_sample_average');
    stamp := substring(part FROM '_p([0-9]+)$');
    IF parent IS NULL OR stamp IS NULL THEN
        RAISE EXCEPTION '% is not a dated sample partition', part;
    END IF;
    IF session_user = 'shiso_prune' THEN
        IF parent = 'monitoring_sample' THEN
            upper_bound := to_date(stamp, 'YYYYMMDD') + 1;
            days := shiso_keep_days('monitoring.raw_retention_days', 1);
        ELSE
            upper_bound := (to_date(stamp, 'YYYYMM') + interval '1 month')::date;
            days := shiso_keep_days('monitoring.average_retention_days', 1);
        END IF;
        IF upper_bound > ((now() AT TIME ZONE 'UTC') - make_interval(days => days))::date THEN
            RAISE EXCEPTION '% is inside its keep period', part
                USING ERRCODE = 'insufficient_privilege';
        END IF;
    END IF;
    EXECUTE format('DROP TABLE %I', part);
END $$;

REVOKE ALL ON FUNCTION shiso_prune_create_partition(text, date),
    shiso_prune_drop_partition(text) FROM PUBLIC;
"""

BACKWARD = """
DROP FUNCTION shiso_prune_create_partition(text, date), shiso_prune_drop_partition(text);
"""


class Migration(migrations.Migration):
    dependencies = [("monitoring", "0005_log_request_claim"), ("audit", "0005_keep_rules")]

    operations = [migrations.RunSQL(FORWARD, BACKWARD)]
