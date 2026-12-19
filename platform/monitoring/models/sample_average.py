from django.contrib.postgres.fields import ArrayField
from django.db import models

from monitoring.models.metric import SubjectKind


class SampleAverage(models.Model):
    """Five-minute roll-up of `Sample` (partitioned by month on `bucket_at`). `n` counts the
    non-null values of each position, so a gap never pulls an average towards zero."""

    pk = models.CompositePrimaryKey("subject_kind", "subject_id", "bucket_at")
    subject_kind = models.SmallIntegerField(choices=SubjectKind.choices)
    subject_id = models.UUIDField()
    bucket_at = models.DateTimeField()
    layout = models.SmallIntegerField()
    avg = ArrayField(models.FloatField(null=True))
    min = ArrayField(models.FloatField(null=True))
    max = ArrayField(models.FloatField(null=True))
    n = ArrayField(models.SmallIntegerField())

    class Meta:
        managed = False
        db_table = "monitoring_sample_average"
