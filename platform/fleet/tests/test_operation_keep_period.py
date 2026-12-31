"""Finished operations, with their plans, approvals and results, are kept at least a year: the
setting refuses less and says why, and an installation that holds less is raised by its migration.
(The database's own rule: `tests/test_prune_role.py`.)"""

import json

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from base.audit.models import AuditEvent
from base.configuration.models import Setting
from base.configuration.values import forget, settings_value
from base.retention import KEEP_AT_LEAST_DAYS
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tests.m02_world import ensure_roles

KEY = "fleet.operation_retention_days"


def save(value: str):
    pk = Setting.objects.get(key=KEY).pk
    return api_as(make_admin(f"admin-{value}")).patch(
        f"/api/v1/models/configuration.setting/{pk}", {"value": value}, format="json"
    )


@pytest.mark.django_db
def test_the_setting_refuses_less_than_a_year_and_says_why():
    refused = save("364")
    assert refused.status_code == 400
    message = json.dumps(refused.json())
    assert "at least 365" in message and "approvals" in message
    assert save("365").status_code == 200
    assert "whole number" in json.dumps(save("soon").json())


@pytest.mark.django_db
def test_the_settings_hold_the_one_lowest_period():
    for key in (KEY, "base.audit_retention_days"):
        row = Setting.objects.get(key=key)
        assert (row.floor, row.minimum) == (KEEP_AT_LEAST_DAYS, KEEP_AT_LEAST_DAYS), key


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("stored", "after", "events"), [("30", "365", 1), ("400", "400", 0), (None, None, 0)]
)
def test_an_installed_smaller_value_becomes_a_year(stored, after, events):
    ensure_roles()
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    # The release of that time had no setting with a list to choose from; going back would empty the list.
    Setting.objects.filter(type="choice").delete()
    try:
        MigrationExecutor(connection).migrate([("configuration", "0005_retention_defaults_455")])
        Setting.objects.filter(key=KEY).update(floor=1, value=stored)
        AuditEvent.objects.filter(action="setting.changed").delete()

        MigrationExecutor(connection).migrate(leaves)
        forget()

        row = Setting.objects.get(key=KEY)
        assert (row.floor, row.value) == (365, after)
        assert settings_value(KEY) == int(after or row.default)
        assert AuditEvent.objects.filter(action="setting.changed").count() == events
    finally:
        MigrationExecutor(connection).migrate(leaves)
