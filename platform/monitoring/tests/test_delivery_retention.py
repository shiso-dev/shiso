"""M06-5, decision 0170 point 10.4: deliveries are pruned after a retention period by one scheduled
job. `platform/tests/test_tables_that_grow.py` is locked (p2.lock): its GROWS/BOUNDED lists must
gain `monitoring_channel`, `monitoring_alertrecipient` (BOUNDED) and `monitoring_delivery` (GROWS)
when the tables land; this file checks the new job itself without editing that one."""

import datetime as dt
from io import StringIO

import pytest
from django.core.management import call_command
from django.utils import timezone

from base import scheduling
from base.configuration.values import settings_value
from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from monitoring.tests.channel_helpers import make_incident, make_world, mod

pytestmark = pytest.mark.django_db


def test_a_prune_of_deliveries_is_scheduled_by_the_monitoring_module():
    jobs = [j for j in scheduling.prune_jobs() if j.owner_module == "monitoring"]
    assert any("deliver" in j.command for j in jobs), [j.command for j in jobs]


def test_the_delivery_retention_is_a_setting_of_at_least_one_day():
    assert int(settings_value("monitoring.delivery_retention_days")) >= 1


def test_an_old_delivery_is_pruned_whatever_its_state_and_a_young_one_kept():
    ensure_roles()
    admin = make_admin("retention-admin")
    _, _, env = make_world()
    incident = make_incident(env)
    channel = mod("models").Channel.objects.get(kind="in_app")
    Delivery = mod("models").Delivery
    days = int(settings_value("monitoring.delivery_retention_days"))
    old, young = [], []
    for state in ("queued", "sent", "failed", "gave_up"):
        row = dict(channel=channel, incident=incident, message_kind="opened", recipient_user=admin)
        old.append(Delivery.objects.create(state=state, **row).pk)
        young.append(Delivery.objects.create(state=state, **row).pk)
    Delivery.objects.filter(pk__in=old).update(
        created_at=timezone.now() - dt.timedelta(days=days + 1)
    )
    command = next(
        j.command
        for j in scheduling.prune_jobs()
        if j.owner_module == "monitoring" and "deliver" in j.command
    )
    call_command("prune", command, stdout=StringIO())
    assert set(Delivery.objects.filter(pk__in=old)) == set()
    assert Delivery.objects.filter(pk__in=young).count() == len(young)
