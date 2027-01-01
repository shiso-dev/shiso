"""What a principal may see: built once per request (or worker task) from its live grants.

Lives in `accounts` because it is derived from grants and `base.accounts.services.active_grants`
(which already applies expiry, inactive users and the MFA gate); `tenancy` cannot import
`accounts` without a cycle. Never cache a context across requests: rebuild it from the user.

Two questions, asked apart: where the person reaches (`everywhere`, else the sets of ids) comes
from the places of the grants, and what they may do (`holds`) from the levels stored for them.

Visibility (the approved matrix: a person sees only assigned scope, and only through the grants
whose effective level of "View projects" is not none):
- unscoped administrator grant: everything;
- client grant: the client, all its projects and environments;
- project grant: the project, its environments and its parent client (read-only context);
- environment grant: the environment, its parent project and client (read-only context).
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from functools import cached_property, partial
from typing import Any, NamedTuple, cast

from django.contrib.postgres.expressions import ArraySubquery
from django.db.models import OuterRef, Q, QuerySet
from django.db.models.functions import JSONObject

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
    # A grant that counts here has the place Everything: nothing is out of reach.
    everywhere: bool = False
    # Ignored where `everywhere`; empty for users without a live grant.
    client_ids: frozenset[int] = frozenset()
    project_ids: frozenset[int] = frozenset()
    environment_ids: frozenset[int] = frozenset()
    # Covered by a grant itself (client grant; client or project grant), unlike the sets above,
    # which also hold parents shown only as read context. Operations use these.
    granted_client_ids: frozenset[int] = frozenset()
    granted_project_ids: frozenset[int] = frozenset()
    # The best level rank each permission has in the grants this context was built from.
    ranks: dict[str, int] = field(default_factory=dict, compare=False, repr=False)

    # The context of the same person and grants for one permission; see `holding`.
    narrow: "Callable[..., AuthorityContext] | None" = field(
        default=None, compare=False, repr=False
    )

    def holds(self, permission: str, level: str) -> bool:
        """True if the person holds `permission` at `level` or higher: the one answer for every
        permission (decisions 0049, 0117), from the stored levels; a service account holds only
        what both it and its owner hold (see `for_user`). Computed once, inside the grants query
        that builds the context: asking costs no query."""
        if self.user_id is None:
            return False
        order = list(permission_files.catalogue().level_labels)
        return self.ranks.get(permission, -1) >= order.index(level)

    def holding(self, permission: str, levels: frozenset[str] | None = None) -> "AuthorityContext":
        """Where the grants that give `permission` reach (at one of `levels`, if given), so that
        permission and place come from the same grant. Worked out from the grants already read."""
        if self.narrow is not None:
            return self.narrow(permission, levels)
        return AuthorityContext.for_user(self.user(), permission, levels)

    def user(self) -> User:
        """The person this context belongs to, for a check that needs more than the scope (another
        capability's authority, the kind of account)."""
        # shortcut: one extra query per check that calls it; pass the user through the check
        # signature if more models need it.
        return User.objects.get(pk=cast(int, self.user_id))

    @classmethod
    def for_user(
        cls,
        user: object,
        capability: str | None = None,
        levels: frozenset[str] | None = None,
        readings: "dict[int, Reading] | None" = None,
    ) -> "AuthorityContext":
        """Up to 3 queries: the grants, then the projects and environments they reach.

        With `capability`, only grants whose role has it at a level other than none count. With
        `levels` as well, only grants at one of those levels count (adoption passes all and
        assigned).

        A service account gets the intersection of its own grants and its owner's current
        context, so it loses scope the moment the owner does (grant revoked or expired, owner
        deactivated, owner's MFA gone).

        `readings` keeps what was read of each person for the next question; `authority_of` keeps
        it for one request. Without it the grants are read now.
        """
        if not isinstance(user, User) or not user.is_authenticated:
            return cls(user_id=None)
        if services.is_system_actor(user):  # scheduled work (decision 0170): holds everything
            return _system(user.pk)
        kept = {} if readings is None else readings

        def of(person: User) -> AuthorityContext:
            if person.pk not in kept:
                kept[person.pk] = Reading([person.pk], services.active_grants(person))
            return kept[person.pk].context(person.pk, capability, levels)

        own = of(user)
        if not user.is_service_account:
            return own
        owner = of(user.service_account_owner)  # type: ignore[arg-type]
        if own.is_administrator:  # create_grant forbids it; fail closed if such a row exists
            return cls(user_id=user.pk)
        ranks = {k: min(r, owner.ranks[k]) for k, r in own.ranks.items() if k in owner.ranks}
        narrow = partial(cls.for_user, user, readings=kept)
        if owner.everywhere:  # such an owner limits no place
            return replace(own, ranks=ranks, narrow=narrow)
        return cls(
            user_id=user.pk,
            client_ids=own.client_ids & owner.client_ids,
            project_ids=own.project_ids & owner.project_ids,
            environment_ids=own.environment_ids & owner.environment_ids,
            granted_client_ids=own.granted_client_ids & owner.granted_client_ids,
            granted_project_ids=own.granted_project_ids & owner.granted_project_ids,
            ranks=ranks,
            narrow=narrow,
        )

    @classmethod
    def for_people(
        cls, people: Iterable[User], capability: str | None = None
    ) -> "dict[int, AuthorityContext]":
        """`for_user` of many people by their ID, in the same 3 queries. Only for people: a service
        account, which its owner limits, and the system actor get nothing here."""
        ids = [person.pk for person in people]
        reading = Reading(ids, services.active_grants_of_people(ids))
        return {pk: reading.context(pk, capability) for pk in ids}

    @classmethod
    def _reaching(
        cls, pk: int, grants: list[Any], projects: list[Any], envs: list[Any], ranks: dict[str, int]
    ) -> "AuthorityContext":
        """What one person's grants reach among the projects and environments read for everybody."""
        cids = {g.client for g in grants if g.client}
        pids = {g.project for g in grants if g.project}
        eids = {g.environment for g in grants if g.environment}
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


class _Line(NamedTuple):
    """One live grant with the level of each permission on it: the person's own override if there
    is one, else their role's."""

    role: str
    client: int | None
    project: int | None
    environment: int | None
    levels: dict[str, str]
    only_added: bool = False

    def everything(self) -> bool:
        """A line with no place that is not for only what the person adds."""
        return not (self.client or self.project or self.environment or self.only_added)

    def counts(self, capability: str | None, levels: frozenset[str] | None) -> bool:
        """True if the level of `capability` here is one of `levels` (default: any but none; so
        `request` counts, and callers that need more pass `levels`, decision 0135)."""
        if capability is None:
            return True
        level = self.levels.get(capability)
        return level in levels if levels else level not in (None, "none")


def _levels_of(model: Any, **of: Any) -> ArraySubquery:
    """All levels of a role or a person, as one value of each grant row."""
    pairs = model.objects.filter(**of).values(pair=JSONObject(key="capability", level="level"))
    return ArraySubquery(pairs)


class Reading:
    """The live grants of one or several people, read once, with every level on each line. What
    they reach is read once too, when first asked. Every context is worked out from these rows."""

    def __init__(self, ids: Iterable[int], live_grants: QuerySet[Grant]) -> None:
        self.lines: dict[int, list[_Line]] = {pk: [] for pk in ids}
        rows = live_grants.annotate(
            of_role=_levels_of(RoleCapability, role_id=OuterRef("role_id")),
            of_person=_levels_of(PersonCapability, user_id=OuterRef("user_id")),
        ).values_list(
            "user_id", "role__key", "client_id", "project_id", "environment_id",
            "only_added", "of_role", "of_person",
        )  # fmt: skip
        for pk, role, client, project, environment, only_added, of_role, of_person in rows:
            line = _Line(role, client, project, environment, {}, only_added)
            # `UNSCOPED_ADMINISTRATOR`: a level set on the person takes nothing from that line
            if role == ADMINISTRATOR and line.everything():
                of_person = []
            line.levels.update((p["key"], p["level"]) for p in (*of_role, *of_person))
            self.lines[pk].append(line)

    @cached_property
    def _rows(self) -> tuple[list[Any], list[Any]]:
        """The projects and environments that any line which reaches anything leads to."""
        every = [g for lines in self.lines.values() for g in lines if _reaches(g)]
        cids = {g.client for g in every if g.client}
        pids = {g.project for g in every if g.project}
        eids = {g.environment for g in every if g.environment}
        projects = Project.objects.filter(Q(client_id__in=cids) | Q(id__in=pids))
        envs = Environment.objects.filter(
            Q(client_id__in=cids) | Q(project_id__in=pids) | Q(id__in=eids)
        )
        return (
            list(projects.values_list("id", "client_id")),
            list(envs.values_list("id", "project_id", "client_id")),
        )

    def context(
        self, pk: int, capability: str | None = None, levels: frozenset[str] | None = None
    ) -> AuthorityContext:
        """The context of `pk` from the lines whose level of `capability` is one of `levels`."""
        narrow = partial(self.context, pk)
        lines = [g for g in self.lines[pk] if g.counts(capability, levels)]
        if not lines:
            return AuthorityContext(user_id=pk, narrow=narrow)
        keys = permission_files.catalogue().permissions
        order = list(permission_files.catalogue().level_labels)
        # "View projects" decides which grants reach anything, one grant at a time; what a person
        # holds (`ranks`) still counts every grant.
        reaching = [g for g in lines if _reaches(g)]
        ranks = {
            k: max(
                (
                    order.index(g.levels[k])
                    for g in (reaching if permission.needs_view_projects else lines)
                    if g.levels.get(k) in order
                ),
                default=-1,
            )
            for k, permission in keys.items()
        }
        if any(g.role == ADMINISTRATOR and g.everything() for g in lines):
            return AuthorityContext(
                user_id=pk, is_administrator=True, everywhere=True, ranks=ranks, narrow=narrow
            )
        projects, envs = self._rows if reaching else ([], [])
        found = AuthorityContext._reaching(pk, reaching, projects, envs, ranks)
        return replace(found, narrow=narrow)


def _system(pk: int) -> AuthorityContext:
    catalogue = permission_files.catalogue()
    top = len(catalogue.level_labels) - 1
    found = AuthorityContext(
        user_id=pk,
        is_administrator=True,
        everywhere=True,
        ranks=dict.fromkeys(catalogue.permissions, top),
    )
    return replace(found, narrow=lambda permission, levels=None: found)


def at_least(level: str) -> frozenset[str]:
    """`level` and every level above it, as `holds` compares them."""
    order = list(permission_files.catalogue().level_labels)
    return frozenset(order[order.index(level) :])


def _reaches(line: _Line) -> bool:
    return line.levels.get(permission_keys.VIEW_INVENTORY) in CAPABILITY_LEVELS


def counts_without_view_projects(permission: str, level: str) -> bool:
    """Whether a level gives anything on a grant that views no projects: such a grant reaches no
    client, so only what says itself that All reaches further (`all_help`: every server) is left."""
    declared = permission_files.catalogue().permissions[permission]
    further = bool(declared.all_help) and not declared.needs_view_projects
    return level == permission_files.ALL and further


def may_add_clients(user: User, ctx: AuthorityContext | None = None) -> bool:
    """True if `user` may add clients and projects (DECISIONS 120). A service account never may.
    `ctx`: the person's authority where it is known already; without it the grants are read."""
    if user.is_service_account:
        return False
    ctx = ctx or AuthorityContext.for_user(user)
    return ctx.holds(permission_keys.ADD_CLIENTS, permission_files.ALL)


def line_context(user: User, grant: Grant) -> AuthorityContext:
    """What this one access line of `user` gives by itself."""
    reading = Reading([user.pk], services.active_grants(user).filter(pk=grant.pk))
    return reading.context(user.pk)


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
    reading = Reading([user.pk], services.active_grants(user))
    ctx = reading.context(user.pk, capability, levels)
    return covers_targets(ctx, targets)


def covers_targets(ctx: AuthorityContext, targets: list[dict[str, Any]]) -> bool:
    """Coverage of every target by a context already restricted to the required capability."""
    if not targets or any(t["type"] not in (*TARGET_MODELS, "host") for t in targets):
        return False
    if ctx.everywhere:
        return True
    covered = {
        "client": ctx.granted_client_ids,
        "project": ctx.granted_project_ids,
        "environment": ctx.environment_ids,
        "host": frozenset(),  # hosts belong to no client: only a grant on Everything covers them
    }
    return all(t["id"] in covered[t["type"]] for t in targets)
