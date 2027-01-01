import uuid
from collections import Counter
from collections.abc import Sequence
from typing import Any

from django.conf import settings
from django.contrib.postgres.indexes import GinIndex
from django.db import models

from base.inheritance import computed
from fleet.operations.actions import SERVICE_ACTIONS, action_choices


def status_choices() -> list[tuple[str, str]]:
    """The words of the operation status, in the order of `STATUS_WORDS` (the one source)."""
    from fleet.operations.read_api import STATUS_WORDS

    return [(word, word) for word in dict.fromkeys(STATUS_WORDS.values())]


REASON_LENGTH = 500


class Operation(models.Model):
    class State(models.TextChoices):
        REQUESTED = "requested"
        PLANNING = "planning"
        WAITING_FOR_APPROVAL = "waiting_for_approval", "Waiting for approval"
        QUEUED = "queued"
        RUNNING = "running"
        CANCELING = "canceling", "Cancelling"
        VERIFYING = "verifying"
        SUCCEEDED = "succeeded"
        FAILED = "failed"
        CANCELED = "canceled", "Cancelled"
        REJECTED = "rejected"
        NEEDS_ATTENTION = "needs_attention", "Needs attention"

    status_look = {  # of the words of `status_choices`
        "status": {
            "Queued": ("neutral", "clock"),
            "Running": ("info", "running"),
            "Cancelling": ("info", "running"),
            "Waiting for approval": ("warning", "clock"),
            "Needs attention": ("warning", "warning"),
            "Failed": ("danger", "cross"),
            "Cancelled": ("neutral", "cross"),
            "Rejected": ("danger", "cross"),
            "Succeeded": ("success", "check"),
        }
    }

    # The id later names the Temporal workflow: operation:<installation-id>:<operation-id>.
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    # A human or a service account; PROTECT keeps the history attributable.
    principal = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    action_type = models.CharField(max_length=64, choices=action_choices)
    action_version = models.PositiveIntegerField()
    state = models.CharField(max_length=24, choices=State.choices, default=State.REQUESTED)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    # When the current run began and when it ended (`services.transition`); empty where nobody
    # knows. Waiting, for an approval or for a turn on its server, is not running.
    started_at = models.DateTimeField(null=True, blank=True, editable=False)
    finished_at = models.DateTimeField(null=True, blank=True, editable=False)
    idempotency_key = models.CharField(max_length=200)
    request_hash = models.CharField(max_length=64)  # SHA-256 hex of the canonical request
    targets = models.JSONField()  # canonical list of {"type", "id"}, sorted and deduplicated
    # Whoever asked may not do it themselves, so another person who may has to approve it. Decided
    # when it is made; it cannot be worked out later from the targets and the plan.
    is_request = models.BooleanField(default=False, editable=False)
    reason = models.CharField(max_length=REASON_LENGTH, blank=True, default="", editable=False)
    # When it last asked for a turn on a server and was told to wait; empty once it has its turn.
    turn_asked_at = models.DateTimeField(null=True, blank=True, editable=False)
    # Written once by the workflow's run_action activity, which skips the effect when it is set.
    result = models.JSONField(null=True, blank=True)
    # Somebody took a failed one off Attention (`decisions.deal_with`); a new run empties these.
    dealt_with_at = models.DateTimeField(null=True, blank=True, editable=False)
    dealt_with_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        editable=False,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    dealt_with_note = models.CharField(max_length=500, blank=True, default="", editable=False)

    class Meta:
        indexes = [  # for `ended`: the succeeded ones that hold all targets of a failed one
            GinIndex(
                fields=["targets"],
                opclasses=["jsonb_path_ops"],
                condition=models.Q(state="succeeded"),
                name="operation_succeeded_targets",
            )
        ]
        constraints = [
            # Keys are kept for as long as the operation exists. The only deletion is
            # `fleet.operations.retention` (decisions 0059, 0170), which frees an operation's key
            # only after the retention period (a year for an operation, 30 days for a re-scan,
            # whose key `rescan:<host>:<past slot>` no request can repeat).
            models.UniqueConstraint(
                fields=["principal", "action_type", "idempotency_key"],
                name="operation_idempotency_uniq",
                violation_error_message="This operation was already requested.",
            )
        ]

    @classmethod
    def ended(cls) -> models.Q:
        """The failed ones, and those that need attention, that nobody has to look at any more:
        dealt with, or followed by one of the same kind that succeeded on all of their targets.
        A service one must also name the same service: its target may be only the server."""
        from fleet.operations.models.plan_revision import PlanRevision  # it imports this module

        def named(operation: str | models.OuterRef) -> models.Subquery:
            plans = PlanRevision.objects.filter(operation=models.OuterRef(operation))
            return models.Subquery(plans.order_by("-number").values("content__arguments")[:1])

        good = cls.objects.annotate(named=named("pk")).filter(
            ~models.Q(action_type__in=SERVICE_ACTIONS)
            | models.Q(named=named(models.OuterRef("pk"))),
            state=cls.State.SUCCEEDED,
            action_type=models.OuterRef("action_type"),
            targets__contains=models.OuterRef("targets"),
            finished_at__gt=models.OuterRef("updated_at"),
        )
        # inside the "or", `good` is asked for each failed row, by its index, and never joined
        broken = models.Q(state__in=[cls.State.FAILED, cls.State.NEEDS_ATTENTION])
        return broken & (models.Q(dealt_with_at__isnull=False) | models.Q(models.Exists(good)))

    @property
    def waits_for_turn(self) -> bool:
        """Running by its state, but told to wait for its turn on a server."""
        return self.state == self.State.RUNNING and self.turn_asked_at is not None

    def audit_targets(self) -> list[tuple[str, list[str]]]:
        """(audit target type, ids of that kind of row) whose events belong to this operation's
        history; a higher module overrides this to add the rows it ties to an operation."""
        from fleet.agents.models import AgentTask

        tasks = AgentTask.objects.filter(operation=self).values_list("pk", flat=True)
        return [
            ("operations.operation", [str(self.pk)]),
            ("agents.agenttask", [str(pk) for pk in tasks]),
        ]

    @classmethod
    def retention_holds(cls) -> models.QuerySet["Operation"]:
        """Operations a prune keeps whatever their age: those with a lease still held (an operation
        with no lease row holds nothing). A higher module adds what else it still needs."""
        from fleet.operations.models.resource_lease import ResourceLease

        held = ResourceLease.objects.filter(released_at__isnull=True)
        return cls.objects.filter(pk__in=held.values("operation_id"))

    @classmethod
    def with_own_period(cls) -> models.QuerySet["Operation"]:
        """Operations kept for another period than `fleet.operation_retention_days`; the module
        that adds some prunes them itself."""
        return cls.objects.none()

    @classmethod
    def delete_children(cls, ids: Sequence[uuid.UUID]) -> Counter[str]:
        """Delete every row that hangs off these operations, children first (every foreign key is
        PROTECT); the pruning code then deletes the operations. A higher module adds its own."""
        from base.retention import delete_protected
        from fleet.agents.models import AgentTask, AgentTaskResult
        from fleet.operations.models import (
            Approval,
            OperationTarget,
            OutboxEvent,
            PlanRevision,
            ResourceLease,
        )

        tasks = AgentTask.objects.filter(operation_id__in=ids)
        return Counter(
            results=delete_protected(AgentTaskResult.objects.filter(task__in=tasks)),
            tasks=delete_protected(tasks),
            leases=delete_protected(ResourceLease.objects.filter(operation_id__in=ids)),
            outbox_events=delete_protected(OutboxEvent.objects.filter(operation_id__in=ids)),
            approvals=delete_protected(Approval.objects.filter(operation_id__in=ids)),
            plan_revisions=delete_protected(PlanRevision.objects.filter(operation_id__in=ids)),
            targets=delete_protected(OperationTarget.objects.filter(operation_id__in=ids)),
        )

    @computed(
        store=True,
        depends=["state", "turn_asked_at"],
        field=models.CharField(max_length=24, choices=status_choices, default=""),
    )
    def compute_status(cls, records: Sequence[Any], request: None) -> dict[Any, Any]:
        """The status word shown for the operation (decision 0083)."""
        from fleet.operations.read_api import status_word

        return {operation.pk: status_word(operation) for operation in records}
