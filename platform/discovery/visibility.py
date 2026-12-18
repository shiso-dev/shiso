"""Who sees inventory (decision 0049): the record rules in `discovery/security/` (decision 0164),
read through `access.load().scoped`. Administrators see everything. Anyone else sees resources
linked to an environment their `view_inventory` grants reach, and, when a role of theirs also has
`discover_hosts`, the candidates nobody has linked yet, except those tied to another client's
database. What stays here is what a resource shows of itself: a runtime shows only the databases
of the caller's environments in its derived data (`derived_for`)."""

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


def derived_for(ctx: AuthorityContext, resource: Resource) -> dict[str, Any]:
    """`resource.derived` as this caller may see it: a runtime lists only the databases and
    `members` of the caller's environments, and a PostgreSQL server only its `members` and the
    runtimes (`shared_by`) the caller could open (decision 0095). `shared` and `isolation` are not
    secrets: they say that something is shared, not with whom."""
    derived: dict[str, Any] = resource.derived
    if ctx.is_administrator:
        return derived
    members = [m for m in derived.get("members", []) if m["environment"] in ctx.environment_ids]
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
    scope = [
        e
        for e in derived.get("scope", [])  # no scope yet: show nothing
        if e["environment"] in ctx.environment_ids
        or (
            e["environment"] is None and ctx.holds("discover_hosts", "all")
        )  # a candidate they may see
    ]
    names = [e["database"] for e in scope]
    return {
        **derived, "scope": scope, "databases": names, "affected_scope": names,
        "clients": sorted({e["client"] for e in scope if e["client"]}), "members": members,
    }  # fmt: skip
