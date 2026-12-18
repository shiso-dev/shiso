from django.db import models

from fleet.agents.models import Host
from fleet.operations.models import Operation


class Scan(models.Model):
    class State(models.TextChoices):
        RUNNING = "running"
        SUCCEEDED = "succeeded"
        FAILED = "failed"

    operation = models.OneToOneField(Operation, on_delete=models.PROTECT, related_name="scan")
    host = models.ForeignKey(Host, on_delete=models.PROTECT, related_name="scans")
    state = models.CharField(max_length=10, choices=State.choices, default=State.RUNNING)
    reason = models.CharField(max_length=300, blank=True)  # why it failed (scrubbed)
    # {"<task type>.<probe>": {"status", "detail"?, "missing"?}}: per probe, never one verdict
    probes = models.JSONField(default=dict, blank=True)
    jobs = models.JSONField(default=list, blank=True)  # cron/timer lines that mention backups
    summary = models.JSONField(default=dict, blank=True)  # counts by resource kind
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    @property
    def partial(self) -> bool:
        return any(p.get("status") != "ok" for p in self.probes.values())
