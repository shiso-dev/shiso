"""Somebody who decides too late reads what has happened, the same for Approve and Reject; and an
operation that can never be cancelled says that."""

from typing import Any

import pytest

from base.accounts import action_reasons as reasons
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tests.operations_helpers import env_target
from discovery.tests.test_scan_running import admin_user, post
from fleet.operations.actions import ACTIONS
from fleet.operations.models import Operation

from .agents_helpers import make_host
from .operations_helpers import create, set_state

pytestmark = pytest.mark.django_db
S = Operation.State
URL = "/api/v1/models/operations.operation/"

SAID = [
    (S.REJECTED, "Somebody else has already rejected this operation."),
    (S.RUNNING, "It is already running."),
    (S.VERIFYING, "It is already running."),
    (S.QUEUED, "It is already queued."),
    (S.CANCELING, "It is already being cancelled."),
    (S.CANCELED, "It is already cancelled."),
    (S.SUCCEEDED, "It has already run and succeeded."),
    (S.FAILED, "It has already failed."),
    (S.NEEDS_ATTENTION, "It needs attention now, so there is nothing left to decide."),
    (S.PLANNING, "Its plan is not ready yet."),
    (S.REQUESTED, "Its plan is not ready yet."),
]


@pytest.mark.parametrize(("state", "said"), SAID)
def test_late_approve_and_late_reject_read_the_same(world, state, said):
    admin = make_admin()
    operation = create(admin, [env_target(world.envs["A1-prod"])], "late")
    set_state(Operation.objects.filter(pk=operation.pk), state)
    offered = api_as(admin).get(f"{URL}{operation.pk}").json()["actions"]
    if state != S.QUEUED:  # a queued one may still be approved by a second person
        assert offered["approve"]["reason"] == said
        late = api_as(admin).post(
            f"{URL}{operation.pk}/actions/approve", {"plan_revision": 1}, format="json"
        )
        assert (late.status_code, said in late.content.decode()) == (409, True), late.content
    assert offered["reject"]["reason"] == said
    late = api_as(admin).post(
        f"{URL}{operation.pk}/actions/reject", {"reason": "No."}, format="json"
    )
    assert (late.status_code, said in late.content.decode()) == (409, True), late.content


@pytest.mark.parametrize("state", [S.REQUESTED, S.QUEUED, S.RUNNING, S.SUCCEEDED, S.FAILED])
def test_a_scan_never_can_be_cancelled_and_says_so(state):
    admin = admin_user()
    answer = post(admin, make_host("scanned", enrolled=True))
    assert answer.status_code == 200, answer.content
    operation = Operation.objects.get(action_type="host.discover")
    set_state(Operation.objects.filter(pk=operation.pk), state)
    offered: Any = api_as(admin).get(f"{URL}{operation.pk}").json()["actions"]
    assert offered["cancel"]["reason"] == "A scan cannot be cancelled."
    assert offered["cancel"]["reason"] != reasons.CANCEL_STATE


@pytest.mark.parametrize(
    ("action", "said"),
    [
        ("source.repository.verify", "A repository check cannot be cancelled."),
        ("source.repository.fetch", "A repository fetch cannot be cancelled."),
    ],
)
def test_the_source_jobs_say_their_own_name(action, said):
    assert ACTIONS[action].uncancellable == said
