"""M06-0 (c) and (d), decision 0170: the `monitoring` module loads, declares its two permissions,
`view_logs` grants survive the move from `base` (reversible migration), and the empty Monitoring
menu is not shown."""

import re
from importlib import import_module

import pytest
from django.conf import settings
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from base.accounts import permission_files
from base.accounts.models import ExternalId, RoleCapability
from base.tests.invitations_grants_helpers import make_admin, make_user
from base.view_engine import menu, xml_views

BEFORE = [("accounts", "0030_levels_from_records")]
AFTER = [("accounts", "0031_move_view_logs_external_ids")]
MIGRATION = "base.accounts.migrations.0031_move_view_logs_external_ids"


def declared_by(module_name: str) -> set[str]:
    module = next(m for m in settings.SHISO_MODULES if m.name == module_name)
    keys: set[str] = set()
    for rel in module.manifest.get("data", ()):
        if rel.endswith("_permissions.xml"):
            keys |= set(re.findall(r'name="key">(\w+)<', (module.path / rel).read_text("utf-8")))
    return keys


def test_monitoring_loads_after_the_modules_it_depends_on():
    names = [m.name for m in settings.SHISO_MODULES]
    assert names.index("monitoring") > max(names.index(n) for n in ("base", "fleet", "discovery"))
    module = next(m for m in settings.SHISO_MODULES if m.name == "monitoring")
    assert module.manifest["depends"] == ["base", "fleet", "discovery"]


def test_monitoring_declares_receive_alerts_and_fleet_declares_view_logs():
    assert declared_by("monitoring") == {"receive_alerts"}
    assert "view_logs" in declared_by("fleet")
    assert "view_logs" not in declared_by("base")
    catalogue = permission_files.catalogue().permissions
    assert {"view_logs", "receive_alerts"} <= set(catalogue)

    """M06-0 had none; M06-2 added the first four; M06-3 the four alert models; M06-5 three more."""
    from django.apps import apps

    names = {m.__name__ for m in apps.get_app_config("monitoring").get_models()}
    assert names == {
        "Metric", "ProbeSlot", "Sample", "SampleAverage",
        "AlertRule", "Incident", "MaintenanceWindow", "AlertMute",
        "Channel", "Delivery", "AlertRecipient",
    }  # fmt: skip


@pytest.mark.django_db(transaction=True)
def test_view_logs_grants_and_external_ids_move_forward_and_back():
    table = import_module(MIGRATION).MOVED
    executor = MigrationExecutor(connection)
    leaves = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate(BEFORE)
        ExternalId.objects.all().delete()
        for name in table:
            ExternalId.objects.create(module="base", name=name, model="x", res_id="1")
        MigrationExecutor(connection).migrate(AFTER)
        assert set(ExternalId.objects.values_list("module", "name")) == {
            ("monitoring", name) for name in table
        }
        MigrationExecutor(connection).migrate(BEFORE)
        assert set(ExternalId.objects.values_list("module", "name")) == {
            ("base", name) for name in table
        }
    finally:
        MigrationExecutor(connection).migrate(leaves)


@pytest.mark.django_db
def test_loading_after_the_move_keeps_stored_grants_and_makes_no_duplicates():
    from base.view_engine.data_files import load_data

    load_data()
    RoleCapability.objects.filter(role__key="developer", capability="view_logs").update(
        level="all"
    )  # an administrator's edit
    before = set(RoleCapability.objects.values_list("role__key", "capability", "level"))
    ids = ExternalId.objects.count()
    load_data()
    assert set(RoleCapability.objects.values_list("role__key", "capability", "level")) == before
    assert ExternalId.objects.count() == ids
    owners = set(
        ExternalId.objects.filter(
            name__startswith="accounts_rolecapability_", name__endswith="_view_logs"
        ).values_list("module", flat=True)
    )
    assert owners == {"fleet"}


def test_the_migration_names_every_view_logs_default_the_module_ships():
    table = import_module(MIGRATION).MOVED
    module = next(m for m in settings.SHISO_MODULES if m.name == "fleet")
    text = (module.path / "agents" / "data" / "accounts_rolecapability_data.xml").read_text("utf-8")
    shipped = {r for r in re.findall(r'<record id="(\w+)"', text) if r.endswith("_view_logs")}
    assert set(table) == shipped


@pytest.mark.django_db
def test_the_monitoring_menu_holds_incidents_and_is_hidden_from_a_person_who_may_not_open_it():
    """M06-0 declared the empty menu; M06-3 (h) gives it its first item."""
    group = next(g for g in xml_views.load().groups if g.key == "monitoring.menu_monitoring")
    assert group.label == "Incidents"
    # Odoo's App > Configuration: the lists a person reads, then the ones that set alerts up
    assert [i.label for i in group.items] == [
        "Incidents",
        "Delivery log",
        "Rules",
        "Channels",
        "Recipients",
        "Maintenance windows",
    ]
    request = Request(APIRequestFactory().get("/"))
    request.user = make_user("nobody")  # no grant: the list cannot be opened
    shown = [app["key"] for app in menu.navigation_for(request)["apps"]]
    assert "monitoring.menu_monitoring" not in shown
    request = Request(APIRequestFactory().get("/"))  # a request caches its user's authority
    request.user = make_admin()
    assert "monitoring.menu_monitoring" in [
        app["key"] for app in menu.navigation_for(request)["apps"]
    ]
