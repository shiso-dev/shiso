"""What a principal may see: built once per request (or worker task) from its live grants.

Lives in `accounts` because it is derived from grants and `base.accounts.services.active_grants`
(which already applies expiry, inactive users and the MFA gate); `tenancy` cannot import
`accounts` without a cycle. Never cache a context across requests: rebuild it from the user.

Visibility (the approved matrix: non-administrators see only assigned scope, and only through the
grants whose effective level of "View projects" is not none):
- unscoped administrator grant: everything;
- client grant: the client, all its projects and environments;
- project grant: the project, its environments and its parent client (read-only context);
- environment grant: the environment, its parent project and client (read-only context).
"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, cast

from django.db.models import (
    Case,
    CharField,
    OuterRef,
    Q,
    QuerySet,
    Subquery,
    Value,
    When,
)
from django.db.models.functions import Coalesce

from base.accounts import permission_files, permission_keys, services
from base.accounts.models import ADMINISTRATOR, Grant, PersonCapability, RoleCapability, User
from base.tenancy.models import Client, Environment, Project

TARGET_MODELS: dict[str, type[Client] | type[Project] | type[Environment]] = {
    "client": Client,
    "project": Project,
    "environment": Environment,
}
CAPABILITY_LEVELS = frozenset({permission_files.ALL, permission_files.ASSIGNED})


@dataclass(frozen=True)
class AuthorityContext:
    user_id: int | None
    is_administrator: bool = False
    # Ignored for administrators (they see everything); empty for users without a live grant.
    client_ids: frozenset[int] = frozenset()
    project_ids: frozenset[int] = frozenset()
    environment_ids: frozenset[int] = frozenset()
    # Covered by a grant itself (client grant; client or project grant), unlike the sets above,
    # which also hold parents shown only as read context. Operations use these.
    granted_client_ids: frozenset[int] = frozenset()
    granted_project_ids: frozenset[int] = frozenset()
    # The best level rank each permission has in the grants this context was built from.
    ranks: dict[str, int] = field(default_factory=dict, compare=False, repr=False)

    def holds(self, permission: str, level: str) -> bool:
        """True if the person holds `permission` at `level` or higher: the one answer for every
        permission (decisions 0049, 0117). Administrators hold everything; a service account holds
        only what both it and its owner hold (see `for_user`). Computed once, inside the grants
        query that builds the context: asking costs no query."""
        if self.user_id is None:
            return False
        order = list(permission_files.catalogue().level_labels)
        return self.is_administrator or self.ranks.get(permission, -1) >= order.index(level)

    def user(self) -> User:
        """The person this context belongs to, for a check that needs more than the scope (another
        capability's authority, the kind of account)."""
        # shortcut: one extra query per check that calls it; pass the user through the check
        # signature if more models need it.
        return User.objects.get(pk=cast(int, self.user_id))

    @classmethod
    def for_user(
        cls, user: object, capability: str | None = None, levels: frozenset[str] | None = None
    ) -> "AuthorityContext":
        """Up to 3 queries: the grants, then the projects and environments they reach.

        With `capability`, only grants whose role has it at a level other than none count. With
        `levels` as well, only grants at one of those levels count (adoption passes all and
        assigned).

        A service account gets the intersection of its own grants and its owner's current
        context, so it loses scope the moment the owner does (grant revoked or expired, owner
        deactivated, owner's MFA gone).
        """
        if not isinstance(user, User) or not user.is_authenticated:
            return cls(user_id=None)
        if services.is_system_actor(user):  # scheduled work (decision 0170): an administrator
            return cls(user_id=user.pk, is_administrator=True)
        own = cls._from_grants(user, _capable(user, capability, levels))
        if not user.is_service_account:
            return own
        owner_user: User = user.service_account_owner  # type: ignore[assignment]
        owner = cls._from_grants(owner_user, _capable(owner_user, capability, levels))
        if own.is_administrator:  # create_grant forbids it; fail closed if such a row exists
            return cls(user_id=user.pk)
        if owner.is_administrator:  # an administrator owner limits nothing
            return own
        return cls(
            user_id=user.pk,
            client_ids=own.client_ids & owner.client_ids,
            project_ids=own.project_ids & owner.project_ids,
            environment_ids=own.environment_ids & owner.environment_ids,
            granted_client_ids=own.granted_client_ids & owner.granted_client_ids,
            granted_project_ids=own.granted_project_ids & owner.granted_project_ids,
            ranks={k: min(r, owner.ranks[k]) for k, r in own.ranks.items() if k in owner.ranks},
        )

    @classmethod
    def for_people(
        cls, people: Iterable[User], capability: str | None = None
    ) -> "dict[int, AuthorityContext]":
        """`for_user` of many people by their ID, in the same 3 queries. Only for people: a service
        account, which its owner limits, and the system actor get nothing here."""
        ids = [person.pk for person in people]
        live_grants = services.active_grants_of_people(ids)
        if capability is not None:
            live_grants = capable_grants(live_grants, capability)
        return cls._of_each(ids, live_grants)

    @classmethod
    def _from_grants(
        cls, user: User, live_grants: QuerySet[Grant] | None = None
    ) -> "AuthorityContext":
        """From `live_grants` (default: all of the user's active grants)."""
        if live_grants is None:
            live_grants = services.active_grants(user)
        return cls._of_each([user.pk], live_grants)[user.pk]

    @classmethod
    def _of_each(
        cls, ids: Iterable[int], live_grants: QuerySet[Grant]
    ) -> "dict[int, AuthorityContext]":
        """The context of each person of `ids`, from the grants of all of them."""
        keys = list(permission_files.catalogue().permissions)
        order = list(permission_files.catalogue().level_labels)
        rows = list(
            live_grants.annotate(**{f"lv{n}": effective_level(k) for n, k in enumerate(keys)})
            .values_list("user_id", "role__key", "client_id", "project_id", "environment_id",
                         *(f"lv{n}" for n in range(len(keys))))
        )  # fmt: skip
        found = {pk: cls(user_id=pk) for pk in ids}
        scoped: dict[int, list[Any]] = {}
        for pk, *grant in rows:
            scoped.setdefault(pk, []).append(grant)
        for pk, grants in list(scoped.items()):
            if any(role == ADMINISTRATOR and not (c or p or e) for role, c, p, e, *_ in grants):
                found[pk] = cls(user_id=pk, is_administrator=True)
                del scoped[pk]
        if not scoped:
            return found
        # "View projects" decides which grants reach anything, one grant at a time; what a person
        # holds (`ranks`) still counts every grant.
        sees = 4 + keys.index(permission_keys.VIEW_INVENTORY)
        reaching = {
            pk: [g for g in grants if g[sees] in CAPABILITY_LEVELS] for pk, grants in scoped.items()
        }
        every = [grant for grants in reaching.values() for grant in grants]
        cids, pids, eids = ({grant[n] for grant in every if grant[n]} for n in (1, 2, 3))
        project_rows = list(
            Project.objects.filter(Q(client_id__in=cids) | Q(id__in=pids)).values_list(
                "id", "client_id"
            )
        )
        env_rows = list(
            Environment.objects.filter(
                Q(client_id__in=cids) | Q(project_id__in=pids) | Q(id__in=eids)
            ).values_list("id", "project_id", "client_id")
        )
        for pk, grants in scoped.items():
            ranks = {
                k: max((order.index(g[4 + n]) for g in grants if g[4 + n] in order), default=-1)
                for n, k in enumerate(keys)
            }
            found[pk] = cls._reaching(pk, reaching[pk], project_rows, env_rows, ranks)
        return found

    @classmethod
    def _reaching(
        cls, pk: int, grants: list[Any], projects: list[Any], envs: list[Any], ranks: dict[str, int]
    ) -> "AuthorityContext":
        """What one person's grants reach among the projects and environments read for everybody."""
        cids, pids, eids = ({grant[n] for grant in grants if grant[n]} for n in (1, 2, 3))
        project_rows = [(p, c) for p, c in projects if c in cids or p in pids]
        env_rows = [(e, p, c) for e, p, c in envs if c in cids or p in pids or e in eids]
        return cls(
            user_id=pk,
            client_ids=frozenset(cids | {c for _, c in project_rows} | {c for _, _, c in env_rows}),
            project_ids=frozenset({p for p, _ in project_rows} | {p for _, p, _ in env_rows}),
            environment_ids=frozenset(e for e, _, _ in env_rows),
            granted_client_ids=frozenset(cids),
            granted_project_ids=frozenset(p for p, _ in project_rows),
            ranks=ranks,
        )


def _capable(
    user: User, capability: str | None, levels: frozenset[str] | None = None
) -> QuerySet[Grant] | None:
    """The user's active grants whose role has `capability` at one of `levels` (default: any
    level but none)."""
    if capability is None:
        return None
    return capable_grants(services.active_grants(user), capability, levels)


def effective_level(capability: str) -> Coalesce:
    """The level of `capability` for each grant: the person's own override if there is one, else
    their role's. An administrator line without client, project and environment takes its role's:
    a level set on the person takes nothing from it. Subqueries inside the grants query, never a
    loop per grant.

    A level other than none counts as holding the permission, `request` included; callers that
    need more pass `levels` (decision 0135).
    """
    mine = PersonCapability.objects.filter(user_id=OuterRef("user_id"), capability=capability)
    role = RoleCapability.objects.filter(role_id=OuterRef("role_id"), capability=capability)
    own = Case(
        When(services.UNSCOPED_ADMINISTRATOR, then=Value(None)),
        default=Subquery(mine.values("level")[:1]),
    )
    # the role's level stands once: every subquery is SQL to build, on every request
    return Coalesce(own, Subquery(role.values("level")[:1]), output_field=CharField())


def capable_grants(
    grants: QuerySet[Grant], capability: str, levels: frozenset[str] | None = None
) -> QuerySet[Grant]:
    """`grants` whose effective level of `capability` is one of `levels` (default: any but none)."""
    qs = grants.annotate(capable_level=effective_level(capability))
    if levels:
        return qs.filter(capable_level__in=levels)
    return qs.filter(capable_level__isnull=False).exclude(capable_level="none")


def visible_clients(ctx: AuthorityContext) -> QuerySet[Client]:
    return cast("QuerySet[Client]", _scoped("tenancy.Client", ctx))


def visible_projects(ctx: AuthorityContext) -> QuerySet[Project]:
    return cast("QuerySet[Project]", _scoped("tenancy.Project", ctx))


def visible_environments(ctx: AuthorityContext) -> QuerySet[Environment]:
    return cast("QuerySet[Environment]", _scoped("tenancy.Environment", ctx))


def _scoped(model: str, ctx: AuthorityContext) -> Any:
    """The rows the record rules of `model` show `ctx` (the rules import this module)."""
    from base.view_engine import access

    return access.load().scoped(model, ctx)


def has_capability(
    user: User,
    capability: str,
    targets: list[dict[str, Any]],
    levels: frozenset[str] = CAPABILITY_LEVELS,
) -> bool:
    """True if live grants whose role has `capability` at one of `levels` cover EVERY target.

    `targets` are `{"type": "client|project|environment|host", "id": int}`. Coverage is the rule
    operations use (`granted_client_ids`, `granted_project_ids`, `environment_ids`), computed
    from only the grants whose role has the capability; the level is read from `RoleCapability`
    now, so reconfiguring it takes effect at once. Service accounts, empty or unknown targets and
    targets that do not exist are refused; an unscoped administrator grant covers everything.
    """
    if not user.is_authenticated or user.is_service_account or not targets:
        return False
    if any(t["type"] not in (*TARGET_MODELS, "host") for t in targets):
        return False
    capable = capable_grants(services.active_grants(user), capability, levels)
    ctx = AuthorityContext._from_grants(user, capable)
    return covers_targets(ctx, targets)


def covers_targets(ctx: AuthorityContext, targets: list[dict[str, Any]]) -> bool:
    """Coverage of every target by a context already restricted to the required capability."""
    if not targets or any(t["type"] not in (*TARGET_MODELS, "host") for t in targets):
        return False
    if ctx.is_administrator:
        return True
    covered = {
        "client": ctx.granted_client_ids,
        "project": ctx.granted_project_ids,
        "environment": ctx.environment_ids,
        "host": frozenset(),  # hosts belong to no client: only an administrator grant covers them
    }
    return all(t["id"] in covered[t["type"]] for t in targets)
