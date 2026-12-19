from django.contrib.postgres.fields import ArrayField
from django.db import models

from monitoring.models.metric import SubjectKind


class Sample(models.Model):
    """One row per subject per minute (a PostgreSQL table partitioned by day on `received_at`).

    The table and its partitions are made by migration 0001 and `monitoring_partitions`; Django
    only reads and inserts through this view of it. `v` holds the values by catalogue position;
    NULL in a position means not measured, never zero."""

    pk = models.CompositePrimaryKey("subject_kind", "subject_id", "received_at")
    subject_kind = models.SmallIntegerField(choices=SubjectKind.choices)
    subject_id = models.UUIDField()
    received_at = models.DateTimeField()  # the platform's time, to the minute
    agent_at = models.DateTimeField()  # the agent's own time, to the minute: only for the skew
    layout = models.SmallIntegerField()
    v = ArrayField(models.FloatField(null=True))

    class Meta:
        managed = False
        db_table = "monitoring_sample"
