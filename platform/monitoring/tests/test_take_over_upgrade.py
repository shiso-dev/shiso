"""Upgrading to Take over incidents and to "Only what they add": nobody who could acknowledge
loses it, nobody else gains it, and a line without a place still reaches nothing."""

from typing import Any

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from base.accounts.authority import AuthorityContext
from base.accounts.models import ExternalId, Grant, PersonCapability, RoleCapability
from base.tests.invitations_grants_helpers import make_user
from base.tests.m02_world import ensure_roles
from base.tests.outbox_helpers import committed
from base.view_engine.data_files import load_data

pytestmark = committed
BEFORE = [
    ("accounts", "0038_alter_user_username"),
    ("monitoring", "0014_alter_alertmute_alertmute_user_environment_uniq_and_more"),
]
NEW = ("take_over_incidents", "add_clients")
ROLES = ("operations", "administrator", "developer", "functional_consultant")
# Per role: what an administrator had stored for Receive alerts, and what Take over incidents
# becomes. For operations and administrators the changed value counts both ways, for developers
# the higher of it and the new default.
UPGRADES = {
    "raised": (
        ("all", "none", "all", "assigned"),
        ("all", "none", "all", "assigned"),
    ),
    "lowered": (
        ("none", "assigned", "none", "none"),
        ("none", "assigned", "assigned", "none"),
    ),
    "untouched": (
        ("assigned", "all", "none", "none"),
        ("assigned", "all", "assigned", "none"),
    ),
}
# (role of the person's line, the person's own Receive alerts) -> the level they then hold
PEOPLE = {
    ("operations", "none"): None,
    ("operations", "all"): "all",
    ("operations", None): "assigned",
    ("developer", "none"): "assigned",
    ("developer", "all"): "all",
    ("developer", None): "assigned",
    ("functional_consultant", "assigned"): "assigned",
    ("functional_consultant", "none"): None,
    ("functional_consultant", None): None,
}


def forwards() -> None:
    executor = MigrationExecutor(connection)
    executor.migrate(executor.loader.graph.leaf_nodes())


def stored(permission: str) -> dict[str, str]:
    rows = RoleCapability.objects.filter(capability=permission)
    return dict(rows.values_list("role__key", "level"))


def as_before() -> Any:
    """The database of an installation from before: the old tables, no row of a new permission."""
    ensure_roles()
    load_data()
    MigrationExecutor(connection).migrate(BEFORE)
    RoleCapability.objects.filter(capability__in=NEW).delete()
    PersonCapability.objects.filter(capability__in=NEW).delete()
    for name in NEW:
        ExternalId.objects.filter(
            name__startswith="accounts_rolecapability_", name__endswith=name
        ).delete()
    return MigrationExecutor(connection).loader.project_state(BEFORE).apps


def old_line(old: Any, user: Any, role: str, **place: Any) -> int:
    role_id = old.get_model("accounts", "Role").objects.get(key=role).pk
    line = old.get_model("accounts", "Grant").objects.create(
        user_id=user.pk, role_id=role_id, **place
    )
    return int(line.pk)


@pytest.mark.parametrize("case", UPGRADES)
def test_stored_role_values_keep_who_could_acknowledge(case):
    received, expected = UPGRADES[case]
    try:
        as_before()
        for role, level in zip(ROLES, received, strict=True):
            RoleCapability.objects.filter(role__key=role, capability="receive_alerts").update(
                level=level
            )
        forwards()
        load_data()
        # the role Administrator holds everything, whatever was stored for it
        everything = {"administrator": "all"}
        assert stored("take_over_incidents") == dict(zip(ROLES, expected, strict=True)) | everything
        assert stored("receive_alerts") == dict(zip(ROLES, received, strict=True)) | everything
        assert stored("add_clients") == {
            "administrator": "all",
            "operations": "none",
            "developer": "all",
            "functional_consultant": "all",
        }
        # copied once: what an administrator sets afterwards stays
        RoleCapability.objects.filter(
            role__key="operations", capability="take_over_incidents"
        ).update(level="none")
        load_data()
        assert stored("take_over_incidents")["operations"] == "none"
    finally:
        forwards()


def test_a_persons_own_value_keeps_the_right_and_going_back_loses_nothing():
    try:
        old = as_before()
        people = {}
        for number, (role, own) in enumerate(PEOPLE):
            user = make_user(f"person-{number}")
            old_line(old, user, role)  # a line without a place: it reaches nothing
            if own:
                PersonCapability.objects.create(user=user, capability="receive_alerts", level=own)
            people[role, own] = user
        administrator = make_user("the-admin")
        old_line(old, administrator, "administrator")
        before = set(PersonCapability.objects.values_list("user_id", "capability", "level"))
        forwards()
        load_data()

        def held(user: Any) -> str | None:
            ctx = AuthorityContext.for_user(user, "take_over_incidents")
            for level in ("all", "assigned"):
                if ctx.holds("take_over_incidents", level):
                    return level
            return None

        assert {key: held(user) for key, user in people.items()} == PEOPLE
        for user in people.values():
            [line] = Grant.objects.filter(user=user)
            assert line.only_added is True
            assert not AuthorityContext.for_user(user).client_ids
        assert Grant.objects.get(user=administrator).only_added is False

        MigrationExecutor(connection).migrate(BEFORE)
        left = set(PersonCapability.objects.values_list("user_id", "capability", "level"))
        assert {row for row in left if row[1] == "receive_alerts"} == before
        kept = old.get_model("accounts", "Grant").objects
        assert kept.count() == len(PEOPLE) + 1
        forwards()
        load_data()
        assert {key: held(user) for key, user in people.items()} == PEOPLE
    finally:
        forwards()
