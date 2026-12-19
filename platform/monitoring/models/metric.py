from django.db import models


class SubjectKind(models.IntegerChoices):
    """What a sample row is about. The codes are stored; they live here and nowhere else."""

    HOST = 1  # subject_id is the Agent's primary key
    ENVIRONMENT = 2  # subject_id is the Environment's integer key as a UUID (`subject_uuid`)
    PLATFORM = 3  # subject_id is the nil UUID


class Metric(models.Model):
    """One measured value, declared in data (`data/monitoring_metric_data.xml`).

    `position` is the index in the sample's array for `layout`; for an environment it is the
    index inside one probe slot (a slot holds every environment metric of the layout, one after
    the other). Positions are append-only: a retired metric keeps its position and is no longer
    sent, and a change that cannot be append-only is a new layout (a new data version).
    """

    natural_key_fields = ("key",)

    key = models.CharField(max_length=60, unique=True)  # `host.<name>`, `probe.<name>`, ...
    label = models.CharField(max_length=100)
    unit = models.CharField(max_length=20, blank=True)
    subject_kind = models.SmallIntegerField(choices=SubjectKind.choices)
    layout = models.SmallIntegerField(default=1)
    position = models.SmallIntegerField()
    retired = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["subject_kind", "layout", "position"], name="metric_position_uniq"
            ),
            models.CheckConstraint(condition=models.Q(position__gte=0), name="metric_position_ge0"),
        ]

    def __str__(self) -> str:
        return self.key
