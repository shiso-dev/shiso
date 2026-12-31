"""Who sees inventory (decision 0049): the record rules in `discovery/security/` (decision 0164),
read through `access.load().scoped`. Administrators see everything. Anyone else sees resources
linked to an environment their `view_inventory` grants reach, and the candidates nobody has
linked yet that the rules show them (not on a server two clients share). What stays here is what a
resource shows of itself: a runtime shows only the databases of the caller's environments in its
derived data (`derived_for`)."""

from typing import Any

from django.db.models import QuerySet

from base.accounts.authority import AuthorityContext
from base.view_engine import access
from discovery.models import DriftProposal, Relation, Resource


def visible_resources(ctx: AuthorityContext) -> QuerySet[Resource]:
    return access.load().scoped("discovery.Resource", ctx)


def visible_relations(ctx: AuthorityContext) -> QuerySet[Relation]:
    return access.load().scoped("discovery.Relation", ctx)


def visible_proposals(ctx: AuthorityContext) -> QuerySet[DriftProposal]:
    return access.load().scoped("discovery.DriftProposal", ctx)


# A runtime's configuration names the databases it may serve, other clients' included.
_RUNTIME_DATABASE_KEYS = frozenset({"db_name", "dbfilter"})


def attributes_for(ctx: AuthorityContext, resource: Resource) -> dict[str, Any]:
    """`resource.attributes` as this caller may see it: a runtime's database selection is for
    administrators; everyone else has their own databases in `derived_for`."""
    attributes: dict[str, Any] = resource.attributes
    if ctx.is_administrator or resource.kind != Resource.Kind.RUNTIME:
        return attributes
    return {k: v for k, v in attributes.items() if k not in _RUNTIME_DATABASE_KEYS}


def members_for(ctx: AuthorityContext, resource: Resource) -> list[dict[str, Any]]:
    """The environments sharing `resource` that this caller sees; it asks the database nothing."""
    members: list[dict[str, Any]] = resource.derived.get("members", [])
    if ctx.is_administrator:
        return members
    return [m for m in members if m["environment"] in ctx.environment_ids]


def derived_for(ctx: AuthorityContext, resource: Resource) -> dict[str, Any]:
    """`_derived_for`, computed once per loaded row: a serializer asks from several fields."""
    cached = resource.__dict__.get("_scoped_derived")
    if cached is None or cached[0] is not ctx:
        cached = resource.__dict__["_scoped_derived"] = (ctx, _derived_for(ctx, resource))
    return cached[1]


def _derived_for(ctx: AuthorityContext, resource: Resource) -> dict[str, Any]:
    """`resource.derived` as this caller may see it: a runtime lists only the databases and
    `members` of the caller's environments, and a PostgreSQL server only its `members` and the
    runtimes (`shared_by`) the caller could open (decision 0095). `shared` and `isolation` are not
    secrets: they say that something is shared, not with whom."""
    derived: dict[str, Any] = resource.derived
    if ctx.is_administrator:
        return derived
    members = members_for(ctx, resource)
    if resource.kind == Resource.Kind.POSTGRES_SERVER:
        seen = set(
            visible_resources(ctx)
            .filter(
                kind=Resource.Kind.RUNTIME,
                relations_out__kind=Relation.Kind.USES_SERVER,
                relations_out__target=resource,
            )
            .values_list("name", flat=True)
        )
        return {
            **derived, "members": members,
            "shared_by": [n for n in derived.get("shared_by", []) if n in seen],
        }  # fmt: skip
    if resource.kind != Resource.Kind.RUNTIME:
        return derived
    unlinked = set(  # what this runtime serves: a same-named database elsewhere is another one
        visible_resources(ctx)
        .filter(
            environment=None,
            relations_in__kind=Relation.Kind.SERVES,
            relations_in__source=resource,
        )
        .values_list("name", flat=True)
    )
    scope = [
        e
        for e in derived.get("scope", [])  # no scope yet: show nothing
        if e["environment"] in ctx.environment_ids
        or (e["environment"] is None and e["database"] in unlinked)  # a candidate the rules show
    ]
    names = [e["database"] for e in scope]
    return {
        **derived, "scope": scope, "databases": names, "affected_scope": names,
        "clients": sorted({e["client"] for e in scope if e["client"]}), "members": members,
    }  # fmt: skip
