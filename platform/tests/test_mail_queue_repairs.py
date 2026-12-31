"""Ways the email queue and the alert delivery log must hold up when things go wrong: a worker
that dies on every send, a next attempt from a wrong clock, a result the log did not take over, a
mail server that is off, and a stored wait that does not count."""

from contextlib import suppress
from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from base.configuration import services as configuration
from base.configuration.models import Setting
from base.mail_server import services
from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from monitoring.tests.channel_helpers import (
    fake_smtp,
    make_channel,
    make_incident,
    make_world,
    mod,
    sample_kind_class,
    set_setting,
)
from tests.test_mail_queue import (  # noqa: F401  (fixtures)
    Died,
    add,
    alert,
    deliveries,
    due,
    mail_server,
    mails,
    only_delivery,
    queue,
    source,
)

pytestmark = pytest.mark.django_db
UNFINISHED = "Gave up: the last attempts did not finish."


def deliveries_of(channel: Any) -> Any:
    return mod("models").Delivery.objects.filter(channel=channel)


def run_until_stopped(send: Any, row: Any, runs: int = 12) -> Any:
    """`send` at each time the row is due, although the worker dies in it every time."""
    now = timezone.now()
    for _ in range(runs):
        with suppress(Died):
            send(now)
        found = row()
        if found.next_attempt_at is None:
            return found
        now = found.next_attempt_at
    return row()


# ---- a worker that dies every time -------------------------------------------------------------


def test_an_email_whose_worker_dies_every_time_stops_at_the_limit(source, monkeypatch):  # noqa: F811
    calls: list[int] = []

    def deliver(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        raise Died

    set_setting("base.mail_max_attempts", "5")
    monkeypatch.setattr(services, "deliver", deliver)
    mail_server(2525)
    add()
    row = run_until_stopped(due, mails().get)
    assert len(calls) == 5
    assert (row.state, row.last_error) == ("gave_up", UNFINISHED) and row.stopped_at
    assert source.settled == [("gave_up", 6)]


def test_a_message_whose_worker_dies_every_time_stops_at_the_limit():
    calls: list[Any] = []
    contract = mod("channels.contract")

    class Dies(sample_kind_class(calls)):  # type: ignore[misc]
        def send(self, message: Any, channel: Any, recipient: Any) -> Any:
            calls.append(1)
            raise Died

    set_setting("base.mail_max_attempts", "3")
    contract.register(Dies)
    try:
        ensure_roles()
        make_admin("dies-admin")
        _, _, env = make_world()
        channel = make_channel("sample_chat", "Chat")
        mod("dispatch").dispatch(make_incident(env), "opened")
        row = run_until_stopped(
            lambda now: mod("delivery").send_due(now=now),
            lambda: deliveries_of(channel).get(),
        )
    finally:
        contract.unregister("sample_chat")
    assert len(calls) == 3
    assert (row.state, row.last_error) == ("gave_up", UNFINISHED)


# ---- a next attempt too far in the future -------------------------------------------------------


def test_an_email_waiting_longer_than_any_wait_can_be_is_due(source):  # noqa: F811
    row = add()
    now = timezone.now()
    mails().filter(pk=row.pk).update(next_attempt_at=now + timedelta(days=7))
    assert queue().claim(now) is None
    mails().filter(pk=row.pk).update(next_attempt_at=now + timedelta(days=400))
    claimed = queue().claim(now)
    assert claimed.pk == row.pk and claimed.attempts == 1
    assert queue().claim(now) is None


def test_a_message_waiting_longer_than_any_wait_can_be_is_due(alert):  # noqa: F811
    mod("models").Delivery.objects.exclude(channel__kind="email").delete()  # claim takes any
    now = timezone.now()
    deliveries().update(state="failed", attempts=1, next_attempt_at=now + timedelta(days=7))
    assert mod("delivery").claim(now) is None
    deliveries().update(next_attempt_at=now + timedelta(days=400))
    claimed = mod("delivery").claim(now)
    assert claimed.attempts == 2
    assert mod("delivery").claim(now) is None


# ---- a result the delivery log did not take over ------------------------------------------------


def test_the_log_catches_up_with_a_result_it_did_not_take_over(alert, monkeypatch):  # noqa: F811
    def broken(row: Any) -> None:
        raise RuntimeError("database gone")

    found = queue()._sources["monitoring.delivery"]
    contract = mod("channels.contract")
    chats: list[Any] = []
    with fake_smtp() as smtp:
        mail_server(smtp.port)
        with monkeypatch.context() as patch:
            patch.setitem(
                queue()._sources, "monitoring.delivery", queue().Source(found.compose, broken)
            )
            mod("delivery").send_due()
            assert only_delivery().state == "queued" and mails().get().state == "sent"
            contract.register(sample_kind_class(chats))
            try:  # a log that still cannot be written holds nothing else back
                make_channel("sample_chat", "Chat")
                mod("dispatch").dispatch(only_delivery().incident, "reminder")
                deliveries().filter(message_kind="reminder").delete()
                mod("delivery").send_due()
            finally:
                contract.unregister("sample_chat")
            assert chats
        mod("delivery").send_due()
        row = only_delivery()
        assert (row.state, row.attempts, row.sent_at) == ("sent", 1, mails().get().stopped_at)
        mails().all().delete()
        mod("delivery").send_due(now=timezone.now() + timedelta(days=8))
        assert len(smtp.messages) == 1


# ---- an alert that was tried, and no mail server ------------------------------------------------


@pytest.mark.parametrize("tried", [1, 2])
def test_an_alert_tried_before_the_hand_over_waits_for_the_mail_server(alert, tried):  # noqa: F811
    deliveries().update(state="failed", attempts=tried, next_attempt_at=timezone.now())
    mod("delivery").send_due()
    row = only_delivery()
    assert (row.state, row.attempts, row.last_error) == ("failed", tried + 1, services.NO_SERVER)
    assert row.next_attempt_at
    with fake_smtp() as smtp:
        mail_server(smtp.port)
        due(row.next_attempt_at)
    assert len(smtp.messages) == 1 and only_delivery().state == "sent"


# ---- a stored wait that does not count ----------------------------------------------------------


def test_the_setting_says_when_its_stored_wait_does_not_count():
    def said() -> str:
        return configuration.warning(Setting.objects.get(key="base.mail_retry_minutes"))

    set_setting("base.mail_retry_minutes", "1,5,30")
    assert said() == ""
    set_setting("base.mail_retry_minutes", "1530120")
    assert "1,5,30,120" in said() and "a week" in said()
