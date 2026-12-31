"""The operations that belong to a project or to a resource, for the tab on its page. They narrow
the list a person may see anyway (`services.visible_operations`), and nothing here names a target a
second time: a project is that of the targets, a resource is what the steps of the plan are for."""

from collections.abc import Iterable
from typing import Any

from django.db.models import OuterRef, Q, Subquery

from base.accounts.authority import AuthorityContext, visible_environments
from base.accounts.permission_keys import VIEW_INVENTORY
from fleet.operations.models import OperationTarget, PlanRevision

NONE = Q(pk__in=[])
# where a step on a server names its environment: the operation's target is the server only
NAMED = "content__effects__0__args__environment"


def within_project(user: Any, project_id: int) -> Q:
    """On the project itself or on any of its environments."""
    targets = OperationTarget.objects.filter(
        Q(target_project=project_id) | Q(target_environment__project=project_id)
    )
    return Q(pk__in=targets.values("operation"))


def naming(environment_id: int) -> Q:
    """Whose plan names the environment, beside its targets."""
    plans = PlanRevision.objects.filter(**{NAMED: environment_id})
    return Q(pk__in=plans.values("operation"))


def in_environment(user: Any, environment_id: int) -> Q:
    """On the environment, or for it on its server. A plan says nothing to a person who does not
    see the environment."""
    targets = OperationTarget.objects.filter(target_environment=environment_id)
    found = Q(pk__in=targets.values("operation"))
    seen = visible_environments(AuthorityContext.for_user(user)).filter(pk=environment_id)
    return found | naming(environment_id) if seen.exists() else found


def first_steps(operations: list[Any]) -> dict[Any, Any]:
    """The first step of each operation's newest plan, in one query."""
    plans = PlanRevision.objects.filter(operation__in=[o.pk for o in operations])
    return dict(plans.order_by("number").values_list("operation_id", "content__effects__0"))


def environments_of(operations: list[Any], steps: dict[Any, Any]) -> dict[Any, int]:
    """The one environment each operation is for: its target, or what its first step names."""
    found = {}
    for operation in operations:
        targets = operation.targets
        if len(targets) == 1 and targets[0]["type"] == "environment":
            found[operation.pk] = targets[0]["id"]
        elif named := ((steps.get(operation.pk) or {}).get("args") or {}).get("environment"):
            found[operation.pk] = named
    return found


def on_resource(user: Any, resource_id: int) -> Q:
    """Whose newest plan names the resource: an Odoo service by the name its lease has
    (`service:<host id>.<name>`), a database by its id. One this person may not open answers like
    one that does not exist.
    shortcut: reads the plan of every operation that is kept; an index on the steps would help once
    there are hundreds of thousands."""
    from base.view_engine import access

    page = AuthorityContext.for_user(user, VIEW_INVENTORY)
    resource = access.load().scoped("discovery.Resource", page).filter(pk=resource_id).first()
    step = _step_of(resource) if resource else None
    return naming_step(step) if step else NONE


def naming_step(step: dict[str, Any]) -> Q:
    """Whose newest plan holds a step with these values."""
    newest = PlanRevision.objects.filter(operation=OuterRef("operation")).order_by("-number")
    plans = PlanRevision.objects.filter(
        pk=Subquery(newest.values("pk")[:1]), content__effects__contains=[step]
    )
    return Q(pk__in=plans.values("operation"))


def on_services(runtimes: Iterable[Any]) -> Q:
    """Whose newest plan has a step for one of these Odoo services."""
    found = NONE
    for runtime in runtimes:
        if step := _step_of(runtime):
            found |= naming_step(step)
    return found


def _step_of(resource: Any) -> dict[str, Any] | None:
    """What a step that is for this resource holds; None for a kind that no plan names."""
    if resource.kind == "database":
        return {"database": resource.pk}
    if resource.kind == "runtime":
        name = resource.attributes.get("unit") or resource.status.get("container")
        return {"resource": f"service:{resource.host_id}.{name}"} if name else None
    return None
