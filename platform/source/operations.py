""" "Verify" and "Fetch now" as operations: work that starts on a page and runs in the worker is
always one. They only read, so nobody approves them. Their target is the project, and they name the
repository by number alone: the address and the key are read when they run."""

from dataclasses import replace
from typing import Any
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.db.models import BigIntegerField, Exists, F, OuterRef, QuerySet, TextField
from django.db.models.fields.json import KeyTextTransform, KeyTransform
from django.db.models.functions import Cast

from base.accounts.authority import AuthorityContext
from base.accounts.models import User
from base.accounts.scoping import Conflict
from base.accounts.services import system_actors
from base.configuration.values import settings_value
from base.tenancy.models import Project
from fleet.operations.actions import Action
from fleet.operations.models import Operation, PlanRevision
from fleet.operations.services import TERMINAL, create_operation, hold_place
from source.models import Repository
from source.permission_keys import MANAGE_SOURCE

VERIFY, FETCH = "source.repository.verify", "source.repository.fetch"
VERIFYING = "SHISO is verifying this repository now."
FETCHING = "SHISO is fetching this repository now."
VERIFY_FIRST = "SHISO cannot read this repository yet. Verify it first."
MOST_OPEN = 3  # checks of one project: a host that never answers holds up its own project only
TOO_MANY = (
    f"SHISO is running {MOST_OPEN} checks for this project already. Wait until one of them has "
    "ended, then try again."
)
OVER = TERMINAL | {Operation.State.NEEDS_ATTENTION}


def start(person: User, action: str, repository: Repository) -> None:
    """Ask for "Verify" or "Fetch now", as `person`."""
    create_operation(
        person, action_type=action, action_version=1,
        targets=[{"type": "project", "id": repository.project_id}],
        arguments={"repository": repository.pk}, idempotency_key=f"{action}:{uuid4()}",
    )  # fmt: skip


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


def _fetch_subjects(operations: list[Operation], ctx: AuthorityContext) -> dict[Any, str]:
    """Only a trigger link fetches as the system (the scheduled looks make no operation), so its
    fetches say who asked."""
    system = set(system_actors().values_list("pk", flat=True))
    linked = {one.pk for one in operations if one.principal_id in system}
    return {
        pk: f"{path} (trigger link)" if pk in linked else path
        for pk, path in _subjects(operations, ctx).items()
    }


def _plan(targets: list[dict[str, Any]], arguments: dict[str, Any]) -> Repository:
    """The repository, when a check of it can start now."""
    named = _named(targets, arguments)
    if named.select_for_update().first() is None:
        raise ValidationError({"arguments": ["The project has no such repository."]})
    repository = with_open_check(named).get()
    if reason := busy(repository):
        raise Conflict(reason)
    # Counted by operation: a repository that was deleted frees no place.
    hold_place(
        (VERIFY, FETCH),
        {"target_rows__target_project": targets[0]["id"]},
        MOST_OPEN,
        TOO_MANY,
        Project.objects.filter(pk=targets[0]["id"]).values("client"),
        int(settings_value("source.fetches_per_client")),
    )
    return repository


def _plan_verify(
    targets: list[dict[str, Any]], arguments: dict[str, Any], viewer: User
) -> list[dict[str, Any]]:
    _plan(targets, arguments)
    return [{"effect": "verify", **arguments}]


def _plan_fetch(
    targets: list[dict[str, Any]], arguments: dict[str, Any], viewer: User
) -> list[dict[str, Any]]:
    if _plan(targets, arguments).state in Repository.NEEDS_PERSON:
        raise Conflict(VERIFY_FIRST)
    return [{"effect": "fetch", **arguments}]


ACTION = Action(
    title="Verify repository",
    version=1,
    validate=_validate,
    plan=_plan_verify,
    requires_approval=False,
    target_types=frozenset({"project"}),
    workflow="SourceVerifyWorkflow",
    capability=MANAGE_SOURCE,
    subjects=_subjects,
    holds_place=True,
    uncancellable="A repository check cannot be cancelled.",
)
FETCH_ACTION = replace(
    ACTION,
    title="Fetch repository",
    plan=_plan_fetch,
    workflow="SourceFetchWorkflow",
    subjects=_fetch_subjects,
    uncancellable="A repository fetch cannot be cancelled.",
)


def with_open_check(repositories: QuerySet[Repository]) -> QuerySet[Repository]:
    """`verifying` and `fetching`: one for this repository waits or runs. A lost one (needs
    attention) is over, as with a server's scan."""
    return repositories.annotate(verifying=_open(VERIFY), fetching=_open(FETCH))


def _open(action: str) -> Exists:
    named = KeyTextTransform("repository", KeyTransform("arguments", F("content")))
    return Exists(
        PlanRevision.objects.filter(operation__action_type=action)
        .exclude(operation__state__in=OVER)
        .annotate(named=named)
        .filter(named=Cast(OuterRef("pk"), TextField()))
    )


def busy(repository: Any) -> str | None:
    """Why neither can start now; needs `with_open_check`."""
    if repository.verifying:
        return VERIFYING
    return FETCHING if repository.fetching else None
