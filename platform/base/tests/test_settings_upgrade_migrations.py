"""Settings round 3: the two older migrations of the settings store, run the way an upgrade runs
them (decision 0187 points 1 and 4).

- `tenancy.0006` moves the two sign-out limits from the installation row into the store. It runs
  after `configuration.0004` (the hard-range clamp), so 0004 never sees the rows it creates: the
  migration must give them their floor and ceiling itself, or an upgraded install can store
  "forever" as a limit and the automatic sign-out is gone.
- `configuration.0003` renames the re-scan retention key and keeps the administrator's value.
"""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from base.accounts.models import ExternalId
from base.configuration import services
from base.configuration.models import Setting
from base.configuration.values import forget
from base.tests.invitations_grants_helpers import make_user
from base.tests.m02_world import ensure_roles

IDLE, MAX = "base.session_idle_minutes", "base.session_max_hours"
BEFORE_TENANCY_0006 = [
    ("tenancy", "0005_client_contact_details"),
    ("configuration", "0003_rescan_key_moves_to_discovery"),
]
BEFORE_CONFIGURATION_0003 = [("configuration", "0002_setting_floor_ceiling_sensitive")]


def upgrade_from(before, prepare) -> None:
    """Migrate back to `before`, let `prepare(apps)` write the old state, then migrate forward."""
    ensure_roles()
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    MigrationExecutor(connection).migrate(before)
    prepare(MigrationExecutor(connection).loader.project_state(before).apps)
    MigrationExecutor(connection).migrate(leaves)
    forget()


def as_installed_with_changed_limits(apps) -> None:
    """An install whose administrator changed both limits; the rows do not exist yet."""
    apps.get_model("configuration", "Setting").objects.filter(key__in=[IDLE, MAX]).delete()
    row = apps.get_model("tenancy", "PartnerInstallation").objects.get()
    row.idle_timeout_minutes, row.max_session_hours = 30, 8
    row.save()


@pytest.mark.django_db(transaction=True)
def test_upgraded_session_limits_get_a_floor_and_a_ceiling():
    upgrade_from(BEFORE_TENANCY_0006, as_installed_with_changed_limits)
    idle, hours = Setting.objects.get(key=IDLE), Setting.objects.get(key=MAX)
    assert (idle.value, hours.value) == ("30", "8")  # the administrator's choice is kept
    assert (idle.floor, idle.ceiling) == (1, 52_560_000)  # 100 years in minutes
    assert (hours.floor, hours.ceiling) == (1, 876_000)  # 100 years in hours


@pytest.mark.django_db(transaction=True)
def test_an_upgraded_session_limit_cannot_be_saved_beyond_its_ceiling():
    upgrade_from(BEFORE_TENANCY_0006, as_installed_with_changed_limits)
    admin = make_user("upgrade-admin")
    for key, too_big in ((IDLE, "52560001"), (MAX, "876001"), (MAX, "9" * 400)):
        with pytest.raises(ValueError):
            services.change(admin, Setting.objects.get(key=key), too_big)
        assert Setting.objects.get(key=key).value in ("30", "8")


@pytest.mark.django_db(transaction=True)
def test_the_moved_limits_are_security_settings_and_the_installation_columns_are_gone():
    upgrade_from(BEFORE_TENANCY_0006, as_installed_with_changed_limits)
    assert Setting.objects.get(key=IDLE).sensitive and Setting.objects.get(key=MAX).sensitive
    columns = {c.name for c in connection.introspection.get_table_description(
        connection.cursor(), "tenancy_partnerinstallation"
    )}  # fmt: skip
    assert not columns & {"idle_timeout_minutes", "max_session_hours"}


@pytest.mark.django_db(transaction=True)
def test_the_rescan_retention_key_moves_to_discovery_and_keeps_the_stored_value():
    def as_installed_before(apps) -> None:
        Setting.objects.filter(key="discovery.rescan_retention_days").update(
            key="base.rescan_retention_days", value="200"
        )
        ExternalId.objects.create(
            module="base", name="configuration_setting_rescan_retention_days",
            model="configuration.Setting", res_id="1", noupdate=True,
        )  # fmt: skip

    upgrade_from(BEFORE_CONFIGURATION_0003, as_installed_before)
    assert Setting.objects.get(key="discovery.rescan_retention_days").value == "200"
    assert not Setting.objects.filter(key="base.rescan_retention_days").exists()
    assert not ExternalId.objects.filter(
        module="base", name="configuration_setting_rescan_retention_days"
    ).exists()
