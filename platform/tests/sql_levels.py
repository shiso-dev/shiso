"""The levels worked out by the database, as the product did before `authority.Reading`: the copy
that tests compare it with."""

from django.db.models import Case, CharField, OuterRef, QuerySet, Subquery, Value, When
from django.db.models.functions import Coalesce

from base.accounts import services
from base.accounts.models import Grant, PersonCapability, RoleCapability


def effective_level(capability: str) -> Coalesce:
    """The level of `capability` for each grant: the person's own override if there is one, else
    their role's. An administrator line without client, project and environment takes its role's."""
    mine = PersonCapability.objects.filter(user_id=OuterRef("user_id"), capability=capability)
    role = RoleCapability.objects.filter(role_id=OuterRef("role_id"), capability=capability)
    own = Case(
        When(services.UNSCOPED_ADMINISTRATOR, then=Value(None)),
        default=Subquery(mine.values("level")[:1]),
    )
    return Coalesce(own, Subquery(role.values("level")[:1]), output_field=CharField())


def capable_grants(
    grants: QuerySet[Grant], capability: str, levels: frozenset[str] | None = None
) -> QuerySet[Grant]:
    """`grants` whose effective level of `capability` is one of `levels` (default: any but none)."""
    qs = grants.annotate(capable_level=effective_level(capability))
    if levels:
        return qs.filter(capable_level__in=levels)
    return qs.filter(capable_level__isnull=False).exclude(capable_level="none")
