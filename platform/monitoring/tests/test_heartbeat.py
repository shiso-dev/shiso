"""M06-5 point 10 (MR10, DAT-4): one built-in heartbeat, sent through the signed-webhook channel
to an outside address the administrator sets, only when the outbox, the worker and the last run of
every prune are healthy, so an outside dead man's switch notices when SHISO or its jobs stop. Off
until an address is set."""

import datetime as dt

import pytest

from monitoring.tests.channel_helpers import mod, set_setting, tls_hook, webhook_channel

pytestmark = pytest.mark.django_db

SETTING = "monitoring.heartbeat_channel"


@pytest.fixture
def hook(tmp_path, monkeypatch):
    with tls_hook(tmp_path, monkeypatch) as hook:
        yield hook


def test_the_heartbeat_is_off_until_an_address_is_set(hook, monkeypatch):
    webhook_channel(hook.url, name="Dead man's switch")
    monkeypatch.setattr(mod("heartbeat"), "is_healthy", lambda: True)
    set_setting(SETTING, "")
    mod("heartbeat").send_heartbeat()
    assert hook.requests == []


def test_the_heartbeat_is_sent_signed_when_everything_is_healthy(hook, monkeypatch):
    webhook_channel(hook.url, name="Dead man's switch")
    monkeypatch.setattr(mod("heartbeat"), "is_healthy", lambda: True)
    set_setting(SETTING, "Dead man's switch")
    mod("heartbeat").send_heartbeat()
    (request,) = hook.requests
    headers = request["headers"]
    assert {"webhook-id", "webhook-timestamp", "webhook-signature"} <= set(headers)
    assert "heartbeat" in request["body"].lower()


def test_the_heartbeat_is_not_sent_when_something_is_unhealthy(hook, monkeypatch):
    webhook_channel(hook.url, name="Dead man's switch")
    monkeypatch.setattr(mod("heartbeat"), "is_healthy", lambda: False)
    set_setting(SETTING, "Dead man's switch")
    mod("heartbeat").send_heartbeat()
    assert hook.requests == []


def test_an_outbox_event_stuck_for_hours_makes_it_unhealthy():
    from django.utils import timezone

    from fleet.operations.models import OutboxEvent
    from fleet.tests.agents_helpers import make_operation

    assert mod("heartbeat").is_healthy()  # an empty system is healthy
    event = OutboxEvent.objects.create(
        kind="start_workflow", operation=make_operation(), payload={}
    )
    OutboxEvent.objects.filter(pk=event.pk).update(
        created_at=timezone.now() - dt.timedelta(hours=6)
    )
    assert not mod("heartbeat").is_healthy()
