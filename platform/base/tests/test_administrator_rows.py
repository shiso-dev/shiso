"""The role Administrator has every permission at All, stored like any other role's: an upgrade
completes its rows, and a module that declares a permission writes the row."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from lxml import etree

from base.accounts import permission_files
from base.accounts.models import PersonCapability, Role, RoleCapability
from base.tests.invitations_grants_helpers import make_admin
from base.view_engine.data_files import load_data

BEFORE = [("accounts", "0039_grant_only_added")]


def without_a_row(declared: set[str], written: set[str]) -> list[str]:
    return sorted(declared - written)


def written_at_all() -> set[str]:
    """The permissions some module's data file gives the role Administrator at All."""
    from django.conf import settings

    found = set()
    for module in settings.SHISO_MODULES:
        for rel in module.manifest.get("data", ()):
            if not rel.endswith(".xml"):
                continue
            for record in etree.parse(str(module.path / rel)).iter("record"):
                if record.get("model") != "accounts.RoleCapability":
                    continue
                fields = {f.get("name"): f for f in record.iter("field")}
                role = fields["role"].get("ref", "").split(".")[-1]
                if role == "accounts_role_administrator" and fields["level"].text == "all":
                    found.add(fields["capability"].text)
    return found


def test_every_declared_permission_has_its_administrator_row():
    declared = set(permission_files.catalogue().permissions)
    assert declared, "no permission was read"
    assert without_a_row(declared, written_at_all()) == []
    assert without_a_row(declared | {"a_new_one"}, written_at_all()) == ["a_new_one"]


def levels(role: str) -> dict[str, str]:
    rows = RoleCapability.objects.filter(role__key=role)
    return dict(rows.values_list("capability", "level"))


@pytest.mark.django_db(transaction=True)
def test_an_upgrade_completes_the_administrator_rows_and_changes_nothing_else():
    declared = set(permission_files.catalogue().permissions)
    executor = MigrationExecutor(connection)
    leaves = executor.loader.graph.leaf_nodes()
    try:
        load_data()
        admin = make_admin("upgraded")
        PersonCapability.objects.create(user=admin, capability="view_logs", level="none")
        executor.migrate(BEFORE)
        rows = RoleCapability.objects.filter(role=Role.objects.get(key="administrator"))
        rows.filter(capability__in=("view_logs", "add_clients")).delete()
        rows.filter(capability="manage_source").update(level="assigned")
        developer = RoleCapability.objects.filter(role__key="developer")
        developer.filter(capability="view_logs").delete()
        others = {r: levels(r) for r in ("developer", "operations", "functional_consultant")}

        MigrationExecutor(connection).migrate(leaves)

        assert {c: v for c, v in levels("administrator").items() if c in declared} == dict.fromkeys(
            declared, "all"
        )
        assert {r: levels(r) for r in others} == others
        assert PersonCapability.objects.get(user=admin, capability="view_logs").level == "none"
        MigrationExecutor(connection).migrate(BEFORE)  # it can be reversed
        MigrationExecutor(connection).migrate(leaves)
        load_data()

        held = {c: v for c, v in levels("administrator").items() if c in declared}
        assert held == dict.fromkeys(declared, "all")
        assert {r: levels(r) for r in ("operations", "functional_consultant")} == {
            r: others[r] for r in ("operations", "functional_consultant")
        }
        pairs = list(RoleCapability.objects.values_list("role_id", "capability"))
        assert len(pairs) == len(set(pairs))
    finally:
        MigrationExecutor(connection).migrate(leaves)
