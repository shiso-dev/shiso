"""The work this module brings to the main worker (`base/runner/worker.py`): the check behind
"Verify". Its result is what the Git host said; the operation fails only when nobody could ask."""

from django.db import transaction
from temporalio import activity

from base.runner.errors import _db, _non_retryable
from fleet.operations import services as operations
from fleet.operations.models import Operation
from source import services
from source.job_workflows import SourceVerifyWorkflow
from source.models import Repository
from source.operations import VERIFY, repository_of

CHANGED = "The repository was changed or deleted while SHISO asked. Verify it again."
GONE = "The repository was deleted, or belongs to another project now."


def _begin(operation_id: str) -> int:
    """queued -> running, or still running after a lost answer; the repository's number."""
    with transaction.atomic():
        operation = Operation.objects.select_for_update().get(pk=operation_id)
        if operation.action_type != VERIFY:
            raise _non_retryable("not a check of a repository")
        if operation.state == Operation.State.QUEUED:
            operation = operations.transition(operation, Operation.State.RUNNING)
        elif operation.state != Operation.State.RUNNING:
            raise _non_retryable(f"operation is {operation.state}, not queued")
        plan = operations.latest_revision(operation).content
        repository = repository_of(plan["targets"], plan["arguments"])
        if repository is None:
            raise _non_retryable(GONE)
        return repository.pk


@activity.defn(name="source_verify")
@_db
def verify_repository(operation_id: str) -> dict[str, str]:
    """Ask the Git host. Safe to repeat: it changes nothing there, and here it writes the newest
    answer. No transaction is open while it waits for the host."""
    state = services.verify(_begin(operation_id))
    if state is None:
        return {"outcome": "failed", "reason": CHANGED}
    words = Repository.STATES[state][2]
    if state == "service":
        return {"outcome": "failed", "reason": words}
    Operation.objects.filter(pk=operation_id).update(result={"status": words})
    return {"outcome": "succeeded", "reason": ""}


WORKFLOWS = [SourceVerifyWorkflow]
ACTIVITIES = [verify_repository]
