"""M06-5 (a) and (b), decision 0170 point 5: dispatch creates one delivery row per recipient and
channel in the incident's own transaction and sends nothing inline; the every-minute job sends the
due rows, retries with backoff, gives up after a limit, never raises into the evaluator, and a
worker that dies after claiming a row does not send twice without a record."""

import datetime as dt
from typing import Any

import pytest
from django.db import transaction
from django.utils import timezone

from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from monitoring.tests.channel_helpers import (
    make_channel,
    make_incident,
    make_world,
    mod,
    sample_kind_class,
)

pytestmark = pytest.mark.django_db


class Died(BaseException):
    """What a killed worker looks like from inside the send."""


@pytest.fixture
def setup():
    ensure_roles()
    contract = mod("channels.contract")
    sent: list[Any] = []
    state = {"fail": False, "die": False}

    base = sample_kind_class(sent)

    class Flaky(base):  # type: ignore[misc, valid-type]
        def send(self, message, channel, recipient):
            super().send(message, channel, recipient)
            if state["die"]:
                raise Died
            return contract.SendResult(
                ok=not state["fail"], error="chat said no" if state["fail"] else ""
            )

    contract.register(Flaky)
    _, _, env = make_world()
    people = [make_admin("retry-a"), make_admin("retry-b")]
    channel = make_channel("sample_chat", "Chat")
    yield sent, state, env, people, channel
    contract.unregister("sample_chat")


def deliveries(channel: Any) -> Any:
    return mod("models").Delivery.objects.filter(channel=channel).order_by("id")


def test_dispatch_creates_one_row_per_recipient_and_channel_and_sends_nothing(setup):  # (a)
    sent, _, env, people, channel = setup
    mod("dispatch").dispatch(make_incident(env), "opened")
    rows = list(deliveries(channel))
    assert sent == []
    assert len(rows) == len(people)
    assert {r.recipient_user_id for r in rows} == {p.pk for p in people}
    assert {r.state for r in rows} == {"queued"} and {r.message_kind for r in rows} == {"opened"}


def test_the_rows_are_written_in_the_same_transaction_as_the_incident_change(setup):  # (a)
    sent, _, env, _, channel = setup
    with pytest.raises(RuntimeError), transaction.atomic():
        incident = make_incident(env)
        mod("dispatch").dispatch(incident, "opened")
        assert deliveries(channel).exists()
        raise RuntimeError("the incident change rolls back")
    assert not deliveries(channel).exists() and sent == []


def test_a_send_marks_the_row_sent(setup):
    sent, _, env, people, channel = setup
    mod("dispatch").dispatch(make_incident(env), "opened")
    mod("delivery").send_due()
    assert len(sent) == len(people)
    assert {r.state for r in deliveries(channel)} == {"sent"}
    assert {r.attempts for r in deliveries(channel)} == {1}
    mod("delivery").send_due()
    assert len(sent) == len(people)  # a sent row is never sent again


def test_a_failed_delivery_is_retried_later_with_growing_gaps_then_given_up(setup):  # (b)
    sent, state, env, people, channel = setup
    state["fail"] = True
    mod("dispatch").dispatch(make_incident(env), "opened")
    now = timezone.now()
    row_id = deliveries(channel).first().pk
    gaps, seen_attempts = [], []
    for _ in range(12):
        mod("delivery").send_due(now=now)
        row = mod("models").Delivery.objects.get(pk=row_id)
        seen_attempts.append(row.attempts)
        if row.state == "gave_up":
            break
        assert row.state == "failed" and row.last_error == "chat said no"
        assert row.next_attempt_at > now
        gaps.append(row.next_attempt_at - now)
        mod("delivery").send_due(now=now)  # not due yet: nothing is sent
        assert mod("models").Delivery.objects.get(pk=row_id).attempts == row.attempts
        now = row.next_attempt_at
    row = mod("models").Delivery.objects.get(pk=row_id)
    assert row.state == "gave_up" and row.attempts >= 2
    assert gaps == sorted(gaps) and gaps[-1] > gaps[0]  # backoff
    assert (
        len([m for m in sent if m[2] == deliveries(channel).first().recipient_user]) == row.attempts
    )
    before = len(sent)
    mod("delivery").send_due(now=now + dt.timedelta(days=30))
    assert len(sent) == before  # gave_up is final


def test_a_retry_that_succeeds_ends_sent(setup):
    sent, state, env, _, channel = setup
    state["fail"] = True
    mod("dispatch").dispatch(make_incident(env), "opened")
    now = timezone.now()
    mod("delivery").send_due(now=now)
    state["fail"] = False
    later = deliveries(channel).first().next_attempt_at
    mod("delivery").send_due(now=later)
    assert {r.state for r in deliveries(channel)} == {"sent"}


def test_a_failing_channel_never_raises_into_the_evaluator_or_an_operation(setup):  # (b)
    _, state, env, _, channel = setup
    state["fail"] = True
    incident = make_incident(env)
    mod("dispatch").dispatch(incident, "opened")
    mod("delivery").send_due()  # no exception
    incident.refresh_from_db()
    assert incident.state == "open"


def test_a_kind_that_raises_is_recorded_as_a_failure_not_propagated(setup):
    sent, _, env, _, channel = setup
    contract = mod("channels.contract")

    class Raises(contract.ChannelKind):  # type: ignore[misc,name-defined]
        key, contract, fields = "raises", 1, ()

        def send(self, message, channel, recipient):
            raise ConnectionResetError("boom")

    contract.register(Raises)
    try:
        bad = make_channel("raises", "Bad")
        mod("dispatch").dispatch(make_incident(env), "opened")
        mod("delivery").send_due()
    finally:
        contract.unregister("raises")
    rows = list(deliveries(bad))
    assert rows and {r.state for r in rows} == {"failed"}
    assert all("boom" in r.last_error or "ConnectionResetError" in r.last_error for r in rows)
    assert {r.state for r in deliveries(setup[4])} == {"sent"}  # the other channel still sent


def test_a_worker_that_dies_after_claiming_never_sends_twice_without_a_record(setup):  # (b)
    sent, state, env, _, channel = setup
    mod("dispatch").dispatch(make_incident(env), "opened")
    state["die"] = True
    now = timezone.now()
    with pytest.raises(Died):
        mod("delivery").send_due(now=now)
    state["die"] = False
    rows = list(deliveries(channel))
    sent_for: dict[Any, int] = {}
    for m in sent:
        sent_for[m[2].pk] = sent_for.get(m[2].pk, 0) + 1
    # the claim was written before the send: every send so far has a count on its row
    assert all(sent_for.get(r.recipient_user_id, 0) == r.attempts for r in rows if r.attempts)
    assert all(r.attempts >= 1 for r in rows if sent_for.get(r.recipient_user_id))
    mod("delivery").send_due(now=now)  # at once again: a claimed row is not simply re-sent
    after: dict[Any, int] = {}
    for m in sent:
        after[m[2].pk] = after.get(m[2].pk, 0) + 1
    for r in deliveries(channel):
        assert after.get(r.recipient_user_id, 0) == r.attempts  # no send without a count
