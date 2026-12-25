import uuid

from django.db import models

from fleet.agents.models.agent import Agent
from fleet.operations.models import Operation


class AgentTask(models.Model):
    """A task envelope (section 7.1) bound to one agent, plus where its execution stands.

    `state` is the latest state the agent reported (`pending` until it acknowledges). The
    platform's verdict is `status`: a result whose fence was stale at acceptance, or an
    interrupted mutation, makes it `needs_attention`, never a plain success (section 11).
    """

    # of the states, and of `not_run`: a step that was never handed to the agent
    status_look = {
        "state": {
            "pending": ("neutral", "clock", "Waiting"),
            "accepted": ("info", "clock", "Accepted"),
            "started": ("info", "running", "Running"),
            "succeeded": ("success", "check", "Succeeded"),
            "failed": ("danger", "cross", "Failed"),
            "rejected": ("danger", "cross", "Refused"),
            "not_run": ("neutral", "cross", "Not run"),
            "needs_attention": ("warning", "warning", "Needs attention"),
        }
    }

    class State(models.TextChoices):
        PENDING = "pending"
        ACCEPTED = "accepted"
        STARTED = "started"
        SUCCEEDED = "succeeded"
        FAILED = "failed"
        REJECTED = "rejected"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)  # the task_id
    agent = models.ForeignKey(Agent, on_delete=models.PROTECT, related_name="tasks")
    operation = models.ForeignKey(Operation, on_delete=models.PROTECT, related_name="+")
    step_id = models.CharField(max_length=64)
    type = models.CharField(max_length=100)
    type_version = models.PositiveIntegerField()
    protocol = models.PositiveIntegerField(default=1)
    args = models.JSONField()
    args_sha256 = models.CharField(max_length=64)
    resource = models.CharField(max_length=160)
    fencing_generation = models.BigIntegerField()
    authority_ref = models.CharField(max_length=160)
    issued_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    last_offered_at = models.DateTimeField(null=True, blank=True)
    state = models.CharField(max_length=10, choices=State.choices, default=State.PENDING)
    needs_attention = models.BooleanField(default=False)
    attention_reason = models.CharField(
        max_length=32, blank=True
    )  # a key of `fleet.operations.actions.ATTENTION_WORDS`

    class Meta:
        constraints = [
            # At most one task per step of an operation: a retried activity finds the task it
            # made instead of making a second one, so a step never runs twice. Running a step
            # again is a new step_id, decided by a person.
            models.UniqueConstraint(fields=["operation", "step_id"], name="agenttask_one_per_step"),
            models.CheckConstraint(
                name="agenttask_expires_after_issue",
                condition=models.Q(expires_at__gt=models.F("issued_at")),
            ),
            models.CheckConstraint(
                name="agenttask_attention_has_reason",
                condition=models.Q(needs_attention=True) & ~models.Q(attention_reason="")
                | models.Q(needs_attention=False, attention_reason=""),
            ),
        ]
        indexes = [models.Index(fields=["agent", "state", "issued_at"])]

    @property
    def status(self) -> str:
        return "needs_attention" if self.needs_attention else str(self.state)
