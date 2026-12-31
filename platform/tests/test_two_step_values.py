"""TS2 after the security review: stored spellings, the real migration and the list filter."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from base.accounts import services
from base.accounts.models import User
from base.audit.models import AuditEvent
from base.configuration.models import Setting
from base.configuration.values import forget
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tests.m02_world import ensure_roles
from base.tests.setup_admin_helpers import GOOD_PASSWORD as PASSWORD

ROLES = "base.mfa_required_roles"


@pytest.mark.django_db
@pytest.mark.parametrize(
    "stored", ["Everyone", "EVERYONE", " everyone ", "everyone,administrator", "none", "a, b"]
)
def test_n1_a_value_written_past_the_screen_asks_everyone(stored):
    ensure_roles()
    Setting.objects.filter(key=ROLES).update(value=stored)
    forget()
    assert services.mfa_required_for(User.objects.create_user("p", "p@example.com", PASSWORD))


@pytest.mark.django_db
def test_n3_the_filter_leaves_out_who_can_never_sign_in():
    ensure_roles()
    gone = User.objects.create_user("gone", "gone@example.com", PASSWORD, is_archived=True)
    api = api_as(make_admin("boss"))
    url = "/api/v1/models/accounts.user/"
    rows = api.get(f"{url}?is_archived=true&two_step_missing=true").json()["results"]
    assert rows == []
    assert api.get(f"{url}{gone.pk}?is_archived=true").json()["two_step"] == "Not set up"


@pytest.mark.django_db(transaction=True)
def test_n2_the_migration_through_the_real_executor():
    ensure_roles()
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    before = [("configuration", "0009_values_by_type_and_help")]
    try:
        for stored in ("developer", "administrator,developer", None):
            MigrationExecutor(connection).migrate(before)
            Setting.objects.filter(key=ROLES).update(value=stored, default="administrator")
            seen = AuditEvent.objects.filter(action="setting.changed").count()
            MigrationExecutor(connection).migrate(leaves)
            MigrationExecutor(connection).migrate(leaves)
            row = Setting.objects.get(key=ROLES)
            assert (row.default, row.value or row.default) == ("everyone", "everyone")
            changed = AuditEvent.objects.filter(action="setting.changed").count() - seen
            assert changed == (0 if stored is None else 1), stored
    finally:
        MigrationExecutor(connection).migrate(leaves)
        forget()
