from django.db import models


class AlertRule(models.Model):
    """One kind of alert, declared in data (`data/monitoring_alertrule_data.xml`): what it reads,
    when it fails and how many samples in a row open and close an incident. An add-on adds a kind
    with one record; the evaluator names none. `threshold` and `severity` are the live values an
    administrator may change (an upgrade leaves them); the `default_*` pair is what the module
    ships and is rewritten on every upgrade."""

    class Severity(models.TextChoices):
        INFO = "info"
        WARNING = "warning"
        CRITICAL = "critical"

    SEVERITY_LOOK = {
        "info": ("info", "bell"),
        "warning": ("warning", "warning"),
        "critical": ("danger", "warning"),
    }
    status_look = {"severity": SEVERITY_LOOK, "default_severity": SEVERITY_LOOK}

    class Comparator(models.TextChoices):
        GT = "gt", "above"
        GE = "ge", "at or above"
        LT = "lt", "below"
        LE = "le", "at or below"

    natural_key_fields = ("event_type",)

    event_type = models.SlugField(max_length=60, unique=True)
    label = models.CharField(max_length=100, default="")
    # A catalogue key (`probe.state`, `host.uptime_s`, ...) or one `readings.py` derives.
    metric = models.CharField(max_length=60, default="")
    comparator = models.CharField(max_length=2, choices=Comparator.choices, default="gt")
    unit = models.CharField(max_length=20, default="", blank=True)  # of the threshold: "%", "days"
    default_threshold = models.FloatField(default=0)
    threshold = models.FloatField(default=0)
    default_severity = models.CharField(max_length=10, choices=Severity.choices, default="warning")
    severity = models.CharField(max_length=10, choices=Severity.choices, default="warning")
    failed_samples = models.PositiveSmallIntegerField(default=3)  # in a row, to open
    good_samples = models.PositiveSmallIntegerField(default=3)  # in a row, to recover
    holdable = models.BooleanField(default=True)  # a maintenance window may hold its messages

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(failed_samples__gte=1, good_samples__gte=1),
                name="alertrule_counts_ge1",
            )
        ]

    @property
    def opens_when(self) -> str:
        """In words, such as "above 85 %"."""
        return f"{self.get_comparator_display()} {self.threshold_text}"

    def _with_unit(self, value: float) -> str:
        return f"{value:g} {self.unit}".rstrip()

    @property
    def threshold_text(self) -> str:
        """The live threshold with its unit: "85 %"."""
        return self._with_unit(self.threshold)

    @property
    def default_threshold_text(self) -> str:
        return self._with_unit(self.default_threshold)

    def __str__(self) -> str:
        return self.label or self.event_type
