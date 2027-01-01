"""A person's rights are read once per request, with the same answer as reading them each time."""

import traceback
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
from django.contrib.auth.models import AnonymousUser
from django.db import connection
from django.db.models import Q
from django.utils import timezone
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from base.accounts import permission_files, permission_keys, services
from base.accounts.authority import CAPABILITY_LEVELS, AuthorityContext
from base.accounts.models import ADMINISTRATOR, Grant, PersonCapability, Role, User
from base.accounts.scoping import authority_of
from base.tenancy.models import Environment, Project
from base.tests.authority_helpers import api_as, grant, make_user
from base.tests.authority_helpers import world as world
from base.tests.mfa_helpers import add_totp
from discovery.permission_keys import ADOPT_INVENTORY
from fleet.operations.models import Operation, OperationTarget
from fleet.tests.agents_helpers import make_operation
from fleet.tests.operations_helpers import set_state
from tests.sql_levels import capable_grants, effective_level

pytestmark = pytest.mark.django_db

LEVEL_SETS: tuple[frozenset[str] | None, ...] = (
    None,
    frozenset({"all"}),
    CAPABILITY_LEVELS,
    frozenset({"all", "assigned", "sanitized"}),
)


# --- the old reading, a query of its own for every question ------------------------------------


def old_of(user: User, live: Any) -> AuthorityContext:
    permissions = permission_files.catalogue().permissions
    keys = list(permissions)
    order = list(permission_files.catalogue().level_labels)
    grants = list(
        live.annotate(**{f"lv{n}": effective_level(k) for n, k in enumerate(keys)}).values_list(
            "role__key", "client_id", "project_id", "environment_id",
            *(f"lv{n}" for n in range(len(keys))),
        )
    )  # fmt: skip
    if not grants:
        return AuthorityContext(user_id=user.pk)
    sees = 4 + keys.index(permission_keys.VIEW_INVENTORY)
    reaching = [g for g in grants if g[sees] in CAPABILITY_LEVELS]
    cids, pids, eids = ({g[n] for g in reaching if g[n]} for n in (1, 2, 3))
    ranks = {
        # some permissions count only on a line that views projects
        k: max(
            (
                order.index(g[4 + n])
                for g in (reaching if permissions[k].needs_view_projects else grants)
                if g[4 + n] in order
            ),
            default=-1,
        )
        for n, k in enumerate(keys)
    }
    if any(g[0] == ADMINISTRATOR and not (g[1] or g[2] or g[3]) for g in grants):
        return AuthorityContext(
            user_id=user.pk, is_administrator=True, everywhere=True, ranks=ranks
        )
    projects = list(
        Project.objects.filter(Q(client_id__in=cids) | Q(id__in=pids)).values_list(
            "id", "client_id"
        )
    )
    envs = list(
        Environment.objects.filter(
            Q(client_id__in=cids) | Q(project_id__in=pids) | Q(id__in=eids)
        ).values_list("id", "project_id", "client_id")
    )
    return AuthorityContext(
        user_id=user.pk,
        client_ids=frozenset(cids | {c for _, c in projects} | {c for _, _, c in envs}),
        project_ids=frozenset({p for p, _ in projects} | {p for _, p, _ in envs}),
        environment_ids=frozenset(e for e, _, _ in envs),
        granted_client_ids=frozenset(cids),
        granted_project_ids=frozenset(p for p, _ in projects),
        ranks=ranks,
    )


def old_for_user(user: Any, capability: str | None, levels: Any) -> AuthorityContext:
    if not user.is_authenticated:
        return AuthorityContext(user_id=None)
    if services.is_system_actor(user):
        top = len(permission_files.catalogue().level_labels) - 1
        return AuthorityContext(
            user_id=user.pk,
            is_administrator=True,
            everywhere=True,
            ranks=dict.fromkeys(permission_files.catalogue().permissions, top),
        )

    def of(person: User) -> AuthorityContext:
        live = services.active_grants(person)
        return old_of(person, capable_grants(live, capability, levels) if capability else live)

    own = of(user)
    if not user.is_service_account:
        return own
    owner = of(user.service_account_owner)
    if own.is_administrator:
        return AuthorityContext(user_id=user.pk)
    ranks = {k: min(r, owner.ranks[k]) for k, r in own.ranks.items() if k in owner.ranks}
    if owner.everywhere:
        return replace(own, ranks=ranks)
    sets = (
        "client_ids",
        "project_ids",
        "environment_ids",
        "granted_client_ids",
        "granted_project_ids",
    )
    return AuthorityContext(
        user_id=user.pk,
        **{name: getattr(own, name) & getattr(owner, name) for name in sets},
        ranks=ranks,
    )


def people(world: Any) -> dict[str, Any]:
    """Every kind of person whose rights differ."""

    def person(name: str, *lines: tuple[str, dict[str, Any]], totp: bool = True) -> User:
        user = make_user(name)
        for role, scope in lines:
            grant(user, role, **scope)
        if totp:
            add_totp(user)
        return user

    def level(user: User, value: str, *capabilities: str) -> None:
        for capability in capabilities:
            PersonCapability.objects.create(user=user, capability=capability, level=value)

    def account(name: str, owner: User, role: str, **scope: Any) -> User:
        user = User.objects.create(
            username=name, is_service_account=True, service_account_owner=owner
        )
        grant(user, role, **scope)
        return user

    a, a1, b1 = world.a, world.a1, world.b1
    stg, b_stg = world.envs["A1-stg"], world.envs["B1-stg"]
    past = timezone.now() - timedelta(days=1)
    admin = person("admin", ("administrator", {}))
    scoped_admin = person("scoped-admin", ("administrator", {"client": a}))
    both = person("both", ("administrator", {}), ("developer", {"project": b1}))
    mixed = person(
        "mixed",
        ("developer", {"client": a}),
        ("operations", {"project": b1}),
        ("functional_consultant", {"environment": b_stg}),
    )
    levelled = person("levelled", ("developer", {"project": a1}), ("operations", {"client": a}))
    level(levelled, "none", "view_logs", "discover_hosts")
    level(levelled, "request", "approve_prod_change")
    level(levelled, "all", "adopt")
    blind = person("blind", ("developer", {"client": a}))
    level(blind, "none", "view_inventory")
    boss_levelled = person("boss-levelled", ("administrator", {}))
    level(boss_levelled, "none", "view_inventory", "view_logs", "adopt")
    ended = person("ended", ("developer", {"client": a, "expires_at": past}))
    no_totp = person("no-totp", ("administrator", {}), totp=False)
    nobody = person("nobody")
    gone = person("gone", ("developer", {"client": a}))
    owner_gone = person("owner-gone", ("developer", {"client": a}))
    found = {
        "admin": admin,
        "scoped admin": scoped_admin,
        "admin with and without a scope": both,
        "several grants": mixed,
        "levels set": levelled,
        "no View projects": blind,
        "admin with levels set": boss_levelled,
        "expired": ended,
        "admin without two-step": no_totp,
        "nobody": nobody,
        "deactivated": gone,
        "account of an administrator": account("sa-admin", admin, "developer", client=a),
        "account of a person": account("sa-mixed", mixed, "operations", environment=stg),
        "account wider than owner": account("sa-wide", levelled, "developer", client=a),
        "account, owner without grant": account("sa-none", nobody, "developer", client=a),
        "account, owner deactivated": account("sa-gone", owner_gone, "developer", client=a),
        "account with an administrator line": account("sa-boss", mixed, "administrator"),
        "system actor": services.system_actor(),
        "not signed in": AnonymousUser(),
    }
    for user in (gone, owner_gone):
        user.is_active = False
        User.objects.filter(pk=user.pk).update(is_active=False)
    return found


# The old reading builds every level for every question, so all permissions are asked of two
# people only; everybody else is asked these, one of each sort.
ASKED = (permission_keys.VIEW_INVENTORY, ADOPT_INVENTORY, "view_logs")
ALL_ASKED_OF = ("levels set", "account of a person")


def questions(everything: bool = False) -> list[tuple[str | None, frozenset[str] | None]]:
    keys = list(permission_files.catalogue().permissions) if everything else ASKED
    return [(None, None), *((k, levels) for k in keys for levels in LEVEL_SETS)]


def assert_same(found: AuthorityContext, wanted: AuthorityContext, about: Any) -> None:
    assert found == wanted and found.ranks == wanted.ranks, about


def test_every_question_gets_the_answer_of_the_old_reading(world):
    for name, user in people(world).items():
        for capability, levels in questions(name in ALL_ASKED_OF):
            assert_same(
                AuthorityContext.for_user(user, capability, levels),
                old_for_user(user, capability, levels),
                (name, capability, levels),
            )


def test_a_role_level_still_counts_at_the_administrator_line(world):
    boss = make_user("boss")
    grant(boss, "administrator")
    grant(boss, "developer", client=world.a)
    add_totp(boss)
    Role.objects.get(key="administrator").capabilities.filter(capability="view_logs").update(
        level="none"
    )
    for levels in LEVEL_SETS:
        assert_same(
            AuthorityContext.for_user(boss, "view_logs", levels),
            old_for_user(boss, "view_logs", levels),
            levels,
        )


# --- one reading -------------------------------------------------------------------------------


class Readings:
    """The queries that read grants, each with where it was asked from."""

    def __init__(self) -> None:
        self.found: list[str] = []

    def __call__(self, execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        head = sql.split(" WHERE ")[0]
        if 'FROM "accounts_grant"' in sql and '"accounts_grant"."client_id"' in head:
            stack = traceback.extract_stack()
            here = [
                f"{f.filename.split('platform/')[-1]}:{f.lineno}"
                for f in stack
                if "/platform/" in f.filename and "tests/" not in f.filename
            ]
            self.found.append(" < ".join(reversed(here[-6:])))
        return execute(sql, params, many, context)


def request_for(user: User, method: str = "get") -> Request:
    request = Request(getattr(APIRequestFactory(), method)("/"))
    request.user = user
    return request


def test_a_read_request_reads_the_grants_once_for_all_its_questions(world):
    for name, user in people(world).items():
        if not user.is_authenticated or user.is_archived:
            continue
        request, seen = request_for(user), Readings()
        with connection.execute_wrapper(seen):
            answers = [authority_of(request, *question) for question in questions()]
        readers = 2 if user.is_service_account else 1  # the account and its owner
        assert len(seen.found) == readers, (name, seen.found[:3])
        for question, found in zip(questions(), answers, strict=True):
            assert_same(found, AuthorityContext.for_user(user, *question), (name, question))


def test_nothing_is_kept_between_requests_or_passed_to_another_person(world):
    one, other = make_user("one"), make_user("other")
    line = grant(one, "developer", client=world.a)
    grant(other, "developer", client=world.b)
    request = request_for(one)
    assert authority_of(request, "view_inventory").client_ids == {world.a.pk}
    request.user = other
    assert authority_of(request, "view_inventory").client_ids == {world.b.pk}
    line.delete()
    assert authority_of(request_for(one), "view_inventory").client_ids == frozenset()


def test_what_a_write_changes_is_seen_by_what_it_asks_afterwards(world):
    user = make_user("writer")
    line = grant(user, "developer", client=world.a)
    request = request_for(user, "post")
    before = authority_of(request)
    assert before.client_ids == {world.a.pk}
    line.delete()
    assert authority_of(request) is before  # as today: the request keeps the answer it acted on
    assert authority_of(request, "view_inventory").client_ids == frozenset()


def test_a_write_asks_afresh_where_it_did_before(world):
    user = make_user("writer")
    line = grant(user, "developer", client=world.a)
    request = request_for(user, "post")
    ask = (request, "view_inventory", None)
    assert authority_of(*ask, fresh_in_writes=True).client_ids == {world.a.pk}
    line.delete()
    assert authority_of(*ask, fresh_in_writes=True).client_ids == frozenset()


PATHS = (
    "/api/v1/models/tenancy.client/",
    "/api/v1/models/tenancy.project/",
    "/api/v1/models/tenancy.environment/",
    "/api/v1/attention",
)


@pytest.mark.parametrize("who", ["administrator", "developer"])
def test_a_list_and_attention_read_the_grants_once(world, who):
    user = make_user("reader")
    grant(user, who, **({} if who == "administrator" else {"client": world.a}))
    add_totp(user)
    # a plan that waits for approval: Attention asks who may approve it, another question
    waiting = make_operation()
    OperationTarget.objects.create(
        operation=waiting, target_environment=world.envs["A1-stg"], client_id=world.a.pk
    )
    waits = Operation.objects.filter(pk=waiting.pk)
    set_state(waits, "waiting_for_approval", principal=waiting.principal)
    found = {}
    for path in PATHS:
        seen, api = Readings(), api_as(User.objects.get(pk=user.pk))
        with connection.execute_wrapper(seen):
            assert api.get(path).status_code == 200, path
        found[path] = seen.found
    counts = {path: len(seen) for path, seen in found.items()}
    assert counts == dict.fromkeys(PATHS, 1), found
    assert Grant.objects.filter(user=user).count() == 1
