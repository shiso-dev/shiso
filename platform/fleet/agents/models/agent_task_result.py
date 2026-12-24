from django.db import models

from fleet.agents.models.agent_task import AgentTask


class AgentTaskResult(models.Model):
    """One reported journal state of one task, stored exactly as reported (but see
    `fleet.agents.job_answers` for an answer about a job). Append-only (the
    runtime role cannot UPDATE or DELETE it): a stale fence never discards evidence."""

    class Fence(models.TextChoices):
        CURRENT = "current"
        STALE = "stale"
        NOT_APPLICABLE = "not_applicable"

    task = models.ForeignKey(AgentTask, on_delete=models.PROTECT, related_name="results")
    state = models.CharField(max_length=10, choices=AgentTask.State.choices)
    output = models.JSONField(null=True, blank=True)
    error_code = models.CharField(max_length=64, blank=True)
    journal_seq = models.BigIntegerField()
    fence = models.CharField(max_length=14, choices=Fence.choices)
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["task", "state"], name="agenttaskresult_state_uniq")
        ]
