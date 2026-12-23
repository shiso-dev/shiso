# ruff: noqa: E501
"""M06-3 (9), decisions 0170 point 10.4 and 0178: the tables of M06-3 in the growth test.

`test_tables_that_grow.py` is locked, so `conftest.py` registers the new tables in its lists
(`tests/growth_registration.py`) and this file adds the checks of its own. Incident
history is kept 455 days (0178), an administrator setting, then one scheduled job prunes it. A
maintenance window, an alert rule and a mute are configuration: they stay until someone deletes
them."""

from datetime import timedelta

import pytest
from django.core.management import call_command

from base import scheduling
from base.accounts.services import system_actor
from base.audit.models import AuditEvent
from base.configuration.models import Setting
from base.configuration.values import settings_value
from monitoring.tests.alerts_helpers import model
from tests.growth_registration import PRUNE, REASONS, RETENTION, seeder

from . import test_tables_that_grow as growth


def test_the_new_tables_are_registered_as_growing_or_bounded_each_with_its_reason():
    assert growth.GROWS["monitoring_incident"] == (PRUNE, RETENTION)
    assert set(REASONS) <= growth.BOUNDED and not set(REASONS) & set(growth.GROWS)
    assert {"monitoring_incident", *REASONS} <= growth.tables()  # the models exist


@pytest.mark.django_db
def test_incident_history_is_kept_455_days_by_default_as_a_setting_with_a_365_day_minimum():
    assert settings_value(RETENTION) == 455
    assert Setting.objects.get(key=RETENTION).minimum == 365


@pytest.mark.django_db
def test_the_prune_is_scheduled_daily_in_the_monitoring_module_without_the_schema_owner():
    jobs = {job.command: job for job in scheduling.prune_jobs()}
    job = jobs[PRUNE]
    assert (job.owner_module, job.every, job.role) == ("monitoring", timedelta(days=1), "runtime")


@pytest.mark.django_db
@pytest.mark.parametrize("state", ["recovered", "acknowledged", "open"])
def test_an_incident_older_than_its_retention_is_pruned_whatever_its_state_and_a_younger_one_kept(
    state,
):
    days = int(settings_value(RETENTION))
    old, fresh = seeder(timedelta(days=days + 1), state), seeder(timedelta(days=days - 1), state)
    assert old.exists() and fresh.exists()

    call_command("prune", PRUNE, "--dry-run")
    assert old.exists(), "--dry-run deleted something"
    assert not AuditEvent.objects.filter(action__startswith="retention.").exists()

    call_command("prune", PRUNE)
    assert not old.exists() and fresh.exists()
    assert AuditEvent.objects.get(action__startswith="retention.").actor == system_actor()


@pytest.mark.django_db
def test_the_prune_follows_the_setting():
    Setting.objects.filter(key=RETENTION).update(value="400")
    from base.configuration import values

    values.forget()
    old = seeder(timedelta(days=401))
    call_command("prune", PRUNE)
    assert not old.exists()


@pytest.mark.django_db
def test_configuration_rows_are_never_pruned():
    rules = model("AlertRule").objects.count()
    call_command("prune", PRUNE)
    assert model("AlertRule").objects.count() == rules > 0
