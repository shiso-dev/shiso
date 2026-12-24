"""An automatic scan that has not begun (`queued`): nothing serves the background queue, or its
workflow was lost. No second one piles up behind it, the job says that its scans do not run, and
nobody has to wait for it."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.utils import timezone

from base.accounts.services import system_actor
from base.tests.invitations_grants_helpers import api_as, make_admin
from discovery import rescan, scans
from discovery.models import Scan
from discovery.observation import rescan_stale_after
from discovery.retention import rescans
from discovery.tests.test_system_actor_rescan import live_adopted_host
from fleet.agents.models import Agent, Host
from fleet.operations import services
from fleet.operations.models import Operation

pytestmark = pytest.mark.django_db
LONG = rescan_stale_after  # how long a scan may wait


def slot_end(slots_ahead: int = 0) -> datetime:
    """The end of a scan interval: every server is due."""
    length = rescan.slot_seconds()
    now = int(timezone.now().timestamp())
    return datetime.fromtimestamp(now - now % length + (slots_ahead + 1) * length - 1, UTC)


def waiting(host: Host, age: timedelta, key: str = "0") -> Operation:
    """An automatic scan of `host`, made so long ago, that has not begun."""
    operation, _ = services.create_operation(
        system_actor(), action_type="host.discover", action_version=1, arguments={},
        targets=[{"type": "host", "id": host.pk}], idempotency_key=f"rescan:{host.pk}:{key}",
    )  # fmt: skip
    Operation.objects.filter(pk=operation.pk).update(created_at=timezone.now() - age)
    return operation


def begin(operation: Operation, ago: timedelta = timedelta(0)) -> None:
    """What the first step of the workflow does."""
    scans.begin_scan(services.transition(operation, Operation.State.RUNNING))
    Scan.objects.filter(operation=operation).update(started_at=timezone.now() - ago)


# no pile -----------------------------------------------------------------------------------------


def test_a_server_whose_scan_has_not_begun_gets_no_second_one():
    live_adopted_host()
    assert rescan.start_rescans(at=slot_end()) == 1
    assert [rescan.start_rescans(at=slot_end(n)) for n in range(1, 5)] == [0, 0, 0, 0]
    begin(rescans().get())
    assert rescan.start_rescans(at=slot_end(5)) == 1


def test_another_server_is_still_scanned():
    held = live_adopted_host()
    waiting(held, timedelta(hours=1))
    other = live_adopted_host()
    assert rescan.start_rescans(at=slot_end()) == 1
    assert rescans().filter(target_rows__target_host=other).count() == 1


def test_a_lost_scan_holds_its_server_for_a_day_and_not_for_ever():
    host = live_adopted_host()
    lost = waiting(host, timedelta(hours=23))
    assert rescan.start_rescans(at=slot_end()) == 0
    Operation.objects.filter(pk=lost.pk).update(created_at=timezone.now() - timedelta(hours=25))
    assert rescan.start_rescans(at=slot_end()) == 1


# the sign ----------------------------------------------------------------------------------------


def test_scans_that_do_not_begin_are_held_up_and_one_that_begins_ends_it():
    first, second = live_adopted_host(), live_adopted_host()
    one = waiting(first, LONG() - timedelta(minutes=1))
    waiting(second, LONG() - timedelta(minutes=1))
    assert not rescan.held_up()  # a full queue may take a while
    rescans().update(created_at=timezone.now() - LONG() - timedelta(minutes=1))
    assert rescan.held_up()
    begin(one)
    assert not rescan.held_up()


def test_a_persons_scan_does_not_hide_it():
    host = live_adopted_host()
    waiting(host, LONG() * 2)
    mine, _ = services.create_operation(
        make_admin("one"), action_type="host.discover", action_version=1, arguments={},
        targets=[{"type": "host", "id": host.pk}], idempotency_key="mine",
    )  # fmt: skip
    begin(mine)  # it runs on the main worker
    assert rescan.held_up()


def test_one_lost_scan_while_others_begin_is_no_sign():
    waiting(live_adopted_host(), LONG() * 2)
    begin(waiting(live_adopted_host(), timedelta(minutes=5)))
    assert not rescan.held_up()


def test_an_agent_that_does_not_answer_is_no_sign():
    """Its scan has begun; the steps wait for the agent."""
    begin(waiting(live_adopted_host(), LONG() * 2), ago=LONG() * 2)
    assert not rescan.held_up()


def test_an_old_lost_scan_is_no_sign_when_a_later_one_of_the_server_began():
    """The server was away for an hour and is back: nothing began, and nothing is wrong."""
    host = live_adopted_host()
    waiting(host, timedelta(days=3))
    begin(waiting(host, LONG() * 2, key="1"), ago=LONG() * 2)
    assert not rescan.held_up()


@pytest.mark.parametrize("gone", ["agent", "server"])
def test_the_lost_scan_of_a_server_that_is_not_scanned_any_more_is_no_sign(gone):
    host = live_adopted_host()
    waiting(host, LONG() * 2)
    if gone == "agent":
        Agent.objects.filter(host=host).update(last_seen=timezone.now() - timedelta(hours=2))
    else:
        Host.objects.filter(pk=host.pk).update(state=Host.State.REVOKED, revoked_at=timezone.now())
    assert not rescan.held_up()


# a person does not wait for it -------------------------------------------------------------------


def scan_button(host: Host, admin: Any) -> bool:
    body = api_as(admin).get(f"/api/v1/models/agents.host/{host.pk}").json()
    return bool(body["actions"]["scan"]["allowed"])


def test_a_person_may_scan_a_server_whose_automatic_scan_has_not_begun():
    host, admin = live_adopted_host(), make_admin("one")
    automatic = waiting(host, timedelta(hours=1))
    assert scan_button(host, admin)
    url = f"/api/v1/models/agents.host/{host.pk}/actions/scan"
    assert api_as(admin).post(url, {}, format="json").status_code == 200
    assert not scan_button(host, admin)  # a person's own scan holds it from the first moment
    Operation.objects.filter(principal=admin).update(state="succeeded")
    begin(automatic)
    assert not scan_button(host, admin)  # and so does an automatic one that runs
