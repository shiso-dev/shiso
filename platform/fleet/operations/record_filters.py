"""The operations that belong to a project or to a resource, for the tab on its page. They narrow
the list a person may see anyway (`services.visible_operations`), and nothing here names a target a
second time: a project is that of the targets, a resource is what the steps of the plan are for."""

from typing import Any

from django.db.models import OuterRef, Q, Subquery

from base.accounts.authority import AuthorityContext
from base.accounts.permission_keys import VIEW_INVENTORY
from fleet.operations.models import OperationTarget, PlanRevision

NONE = Q(pk__in=[])


def within_project(user: Any, project_id: int) -> Q:
    """On the project itself or on any of its environments."""
    targets = OperationTarget.objects.filter(
        Q(target_project=project_id) | Q(target_environment__project=project_id)
    )
    return Q(pk__in=targets.values("operation"))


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
    if step is None:
        return NONE
    newest = PlanRevision.objects.filter(operation=OuterRef("operation")).order_by("-number")
    plans = PlanRevision.objects.filter(
        pk=Subquery(newest.values("pk")[:1]), content__effects__contains=[step]
    )
    return Q(pk__in=plans.values("operation"))


def _step_of(resource: Any) -> dict[str, Any] | None:
    """What a step that is for this resource holds; None for a kind that no plan names."""
    if resource.kind == "database":
        return {"database": resource.pk}
    if resource.kind == "runtime":
        name = resource.attributes.get("unit") or resource.status.get("container")
        return {"resource": f"service:{resource.host_id}.{name}"} if name else None
    return None
