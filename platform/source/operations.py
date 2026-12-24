""" "Verify" as an operation: work that starts on a page and runs in the worker is always one. It
only reads, so nobody approves it. Its target is the project, and it names the repository by number
alone: the address and the key are read when it runs."""

from typing import Any

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import connection
from django.db.models import BigIntegerField, Exists, F, OuterRef, QuerySet, TextField
from django.db.models.fields.json import KeyTextTransform, KeyTransform
from django.db.models.functions import Cast

from base.accounts.authority import AuthorityContext
from base.accounts.models import User
from base.accounts.scoping import Conflict
from fleet.operations.actions import Action
from fleet.operations.models import Operation, PlanRevision
from fleet.operations.services import TERMINAL
from source.models import Repository
from source.permission_keys import MANAGE_SOURCE

VERIFY = "source.repository.verify"
VERIFYING = "SHISO is verifying this repository now."
MOST_OPEN = 3  # checks of one project: a host that never answers holds up its own project only
TOO_MANY = (
    f"SHISO is running {MOST_OPEN} checks for this project already. Wait until one of them has "
    "ended, then try again."
)
ALL_TAKEN = (
    "SHISO is running as many checks for all projects together as it can at one time. Wait a "
    "moment, then try again."
)
OVER = TERMINAL | {Operation.State.NEEDS_ATTENTION}


def _validate(arguments: Any) -> dict[str, Any]:
    pk = arguments.get("repository") if isinstance(arguments, dict) else None
    if type(pk) is not int or not 0 < pk <= BigIntegerField.MAX_BIGINT or len(arguments) != 1:
        raise ValidationError({"arguments": ['Expected {"repository": number}.']})
    return {"repository": pk}


def _named(targets: list[dict[str, Any]], arguments: dict[str, Any]) -> QuerySet[Repository]:
    """The repository, only when it belongs to the one project the operation is on: the person's
    rights were checked on that project."""
    if len(targets) != 1 or targets[0]["type"] != "project":
        return Repository.objects.none()
    return Repository.objects.filter(pk=arguments["repository"], project_id=targets[0]["id"])


def repository_of(targets: list[dict[str, Any]], arguments: dict[str, Any]) -> Repository | None:
    return _named(targets, arguments).first()


def repositories_of(operations: list[Operation], ctx: AuthorityContext) -> dict[Any, Repository]:
    """The repository of each operation that names one, as far as this person may see it."""
    from base.view_engine import access

    operations = [one for one in operations if one.action_type.startswith("source.repository.")]
    if not operations:
        return {}
    numbers = {
        revision.operation_id: revision.content["arguments"]["repository"]
        for revision in PlanRevision.objects.filter(operation__in=operations).order_by("number")
    }
    seen = access.load().scoped("source.Repository", ctx).in_bulk(set(numbers.values()))
    # A number can come back after an uninstall: only the project's own repository counts.
    return {
        operation.pk: repository
        for operation in operations
        if (repository := seen.get(numbers[operation.pk]))
        and operation.targets == [{"type": "project", "id": repository.project_id}]
    }


def _subjects(operations: list[Operation], ctx: AuthorityContext) -> dict[Any, str]:
    """Never the address, which names a user."""
    return {pk: repository.path for pk, repository in repositories_of(operations, ctx).items()}


def _plan(
    targets: list[dict[str, Any]], arguments: dict[str, Any], viewer: User
) -> list[dict[str, Any]]:
    """One at a time, so two requests cannot both take the last place, whichever way they come."""
    named = _named(targets, arguments)
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(hashtext('source.verify.open'))")
    if named.select_for_update().first() is None:
        raise ValidationError({"arguments": ["The project has no such repository."]})
    if getattr(with_open_check(named).get(), "verifying", False):
        raise Conflict(VERIFYING)
    # Counted by operation, this new one included: a repository that was deleted frees no place.
    started = Operation.objects.filter(action_type=VERIFY).exclude(state__in=OVER)
    if started.filter(target_rows__target_project=targets[0]["id"]).count() > MOST_OPEN:
        raise Conflict(TOO_MANY)
    # Half of the main worker stays free for everything else that people start.
    if started.count() > max(1, settings.SHISO_WORKER_ACTIVITY_SLOTS // 2):
        raise Conflict(ALL_TAKEN)
    return [{"effect": "verify", **arguments}]


ACTION = Action(
    title="Verify repository",
    version=1,
    validate=_validate,
    plan=_plan,
    requires_approval=False,
    target_types=frozenset({"project"}),
    workflow="SourceVerifyWorkflow",
    capability=MANAGE_SOURCE,
    subjects=_subjects,
)


def with_open_check(repositories: QuerySet[Repository]) -> QuerySet[Repository]:
    """`verifying`: a check of this repository waits or runs. A lost one (needs attention) is over,
    as with a server's scan."""
    named = KeyTextTransform("repository", KeyTransform("arguments", F("content")))
    checks = (
        PlanRevision.objects.filter(operation__action_type=VERIFY)
        .exclude(operation__state__in=OVER)
        .annotate(named=named)
        .filter(named=Cast(OuterRef("pk"), TextField()))
    )
    return repositories.annotate(verifying=Exists(checks))
