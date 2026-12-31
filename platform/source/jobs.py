"""The work this module brings to the workers (`base/runner/worker.py`): what runs every minute, and
what stands behind "Verify" and "Fetch now". The result of a check is what the Git host said; it
fails only when nobody could ask. A fetch that brought nothing has failed."""

from django.db import transaction
from temporalio import activity

from base.runner import runs
from base.runner.errors import _db, _non_retryable, sign_of_life
from fleet.operations import services as operations
from fleet.operations.models import Operation
from source import checking, services
from source.job_workflows import (
    SourceFetchWorkflow,
    SourceLaneWorkflow,
    SourceMinuteWorkflow,
    SourceVerifyWorkflow,
)
from source.models import Repository
from source.operations import FETCH, VERIFY, VERIFY_FIRST, repository_of
from source.schedules import MINUTE

CHANGED = "The repository was changed or deleted while SHISO asked. Verify it again."
NOT_COUNTED = (
    "The repository was changed while SHISO fetched it, or Git was still busy with it. Try again."
)
GONE = "The repository was deleted, or belongs to another project now."


def _begin(operation_id: str, action: str) -> Repository:
    """queued -> running, or still running after a lost answer."""
    with transaction.atomic():
        operation = Operation.objects.select_for_update().get(pk=operation_id)
        if operation.action_type != action:
            raise _non_retryable(f"not {action}")
        if operation.state == Operation.State.QUEUED:
            operation = operations.transition(operation, Operation.State.RUNNING)
        elif operation.state != Operation.State.RUNNING:
            raise _non_retryable(f"operation is {operation.state}, not queued")
        plan = operations.latest_revision(operation).content
        repository = repository_of(plan["targets"], plan["arguments"])
        if repository is None:
            raise _non_retryable(GONE)
        return repository


def _has_looked(operation_id: str) -> bool:
    started = Operation.objects.get(pk=operation_id).started_at
    repository = _begin(operation_id, FETCH)
    looked = repository.checked_at
    return repository.state == "works" and bool(started and looked and looked >= started)


def _words(operation_id: str, action: str, state: str) -> str:
    """What the check says of its outcome: the state, and what to do where a limit caused it."""
    words = Repository.STATES[state][2]
    limit = services.limit_reached(_begin(operation_id, action))
    return f"{words}. {limit}" if limit else words


def _keep_status(operation_id: str, action: str, words: str) -> None:
    """What the host said, only on a check of its own kind that runs and waits for it."""
    with transaction.atomic():
        operation = Operation.objects.select_for_update().get(pk=operation_id)
        if operation.action_type != action or operation.state != Operation.State.RUNNING:
            raise _non_retryable(f"not {action} that runs")
        Operation.objects.filter(pk=operation_id).update(result={"status": words})


@activity.defn(name="source_verify")
@_db
def verify_repository(operation_id: str) -> dict[str, str]:
    """Ask the Git host. Safe to repeat: it changes nothing there, and here it writes the newest
    answer. No transaction is open while it waits for the host."""
    state = services.verify(_begin(operation_id, VERIFY).pk)
    if state is None:
        return {"outcome": "failed", "reason": CHANGED}
    words = _words(operation_id, VERIFY, state)
    if state == "service":
        return {"outcome": "failed", "reason": words}
    _keep_status(operation_id, VERIFY, words)
    return {"outcome": "succeeded", "reason": ""}


@activity.defn(name="source_fetch_claim")
@_db
def claim_for_fetch(operation_id: str) -> dict[str, int]:
    """The repository and the seconds a look at it may take; nothing while another look runs, which
    may have asked the host before the push."""
    repository = _begin(operation_id, FETCH)
    if repository.state in Repository.NEEDS_PERSON:
        raise _non_retryable(VERIFY_FIRST)
    return _said(checking.claim_one(repository.pk)) or {}


@activity.defn(name="source_fetched")
@_db
def fetched(operation_id: str, state: str | None) -> dict[str, str]:
    """Success is what the repository says: a look since the start of this operation worked."""
    if state is None or (state == "works" and not _has_looked(operation_id)):
        return {"outcome": "failed", "reason": NOT_COUNTED}
    words = _words(operation_id, FETCH, state)
    if state != "works":
        return {"outcome": "failed", "reason": words}
    _keep_status(operation_id, FETCH, words)
    return {"outcome": "succeeded", "reason": ""}


@activity.defn(name="source_forget")
@_db
def forget_copies() -> int:
    """Remove the copies of deleted repositories; returns how many are still to do."""
    left = services.forget_copies()
    runs.record(MINUTE.id)
    return left


@activity.defn(name="source_due")
@_db
def count_due() -> int:
    return checking.due()


@activity.defn(name="source_claim")
@_db
def claim() -> dict[str, int] | None:
    """The next repository that is due and the seconds a look at it may take."""
    return _said(checking.claim())


def _said(found: checking.Claim | None) -> dict[str, int] | None:
    return {"repository": found.repository, "seconds": found.seconds} if found else None


@activity.defn(name="source_look")
@_db
def look(repository: int) -> str | None:
    with sign_of_life():
        return checking.look(repository)


@activity.defn(name="source_let_go")
@_db
def let_go(repository: int) -> None:
    checking.let_go(repository)


WORKFLOWS = [SourceFetchWorkflow, SourceLaneWorkflow, SourceMinuteWorkflow, SourceVerifyWorkflow]
ACTIVITIES = [
    claim, claim_for_fetch, count_due, fetched, forget_copies, let_go, look, verify_repository,
]  # fmt: skip
