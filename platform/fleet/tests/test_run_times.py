"""When a job began to run and when it ended, the words the operation's page says, and what
somebody reads who decides too late."""

from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from base.accounts.models import User
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tests.operations_helpers import env_target
from fleet.operations import services
from fleet.operations.models import Operation

from .agents_helpers import make_operation
from .operations_helpers import create, set_state

pytestmark = pytest.mark.django_db
S = Operation.State
URL = "/api/v1/models/operations.operation/"


def walk(*states: str) -> Operation:
    operation = make_operation()
    for state in states:
        operation = services.transition(operation, state)
    return operation


RUN = (S.PLANNING, S.QUEUED, S.RUNNING)


def page(operation: Operation, reader: Any = None) -> dict[str, Any]:
    known = User.objects.filter(username="timekeeper")
    reader = reader or known.first() or make_admin("timekeeper")
    data: dict[str, Any] = api_as(reader).get(f"{URL}{operation.pk}").json()
    return data


def test_a_job_that_waits_to_run_has_no_times():
    operation = walk(S.PLANNING, S.QUEUED)
    assert (operation.started_at, operation.finished_at) == (None, None)
    assert page(operation)["run_time"] == ""


@pytest.mark.parametrize(
    "end", [(S.VERIFYING, S.SUCCEEDED), (S.FAILED,), (S.CANCELING, S.CANCELED)]
)
def test_a_job_keeps_when_it_began_and_ended(end):
    operation = walk(*RUN)
    began = operation.started_at
    assert began is not None and operation.finished_at is None
    for state in end:
        operation = services.transition(operation, state)
    operation.refresh_from_db()
    assert operation.started_at == began
    assert operation.finished_at and operation.finished_at >= began


def test_a_job_cancelled_before_it_ran_says_nothing():
    operation = walk(S.PLANNING, S.QUEUED, S.CANCELED)
    assert operation.started_at is None
    assert page(operation)["run_time"] == ""


def test_an_end_nobody_knows_stays_empty_also_when_closed_by_hand():
    operation = walk(*RUN, S.NEEDS_ATTENTION)
    assert operation.finished_at is None and page(operation)["run_time"] == ""
    operation = services.transition(operation, S.FAILED)
    assert operation.finished_at is None and page(operation)["run_time"] == ""


def test_a_new_run_forgets_the_old_one():
    operation = walk(*RUN, S.NEEDS_ATTENTION, S.QUEUED)
    assert (operation.started_at, operation.finished_at) == (None, None)


@pytest.mark.parametrize(
    "ran, words",
    [
        (timedelta(seconds=20), "less than 1 min"),
        (timedelta(minutes=2, seconds=50), "2 min"),
        (timedelta(hours=3, minutes=5), "3 h 5 min"),
        (timedelta(days=3), "3 days"),
    ],
)
def test_the_words_say_how_long(ran, words):
    operation = walk(*RUN)
    rows = Operation.objects.filter(pk=operation.pk)
    rows.update(started_at=timezone.now() - ran)
    assert page(operation)["run_time"] == f"Running for {words}"
    now = timezone.now()
    rows.update(state=S.SUCCEEDED, started_at=now - ran, finished_at=now)
    assert page(operation)["run_time"] == f"Took {words}"


def test_an_old_row_says_nothing():
    """The migration leaves what ran before it empty."""
    operation = make_operation()
    rows = Operation.objects.filter(pk=operation.pk)
    for state in (S.RUNNING, S.SUCCEEDED):
        rows.update(state=state)
        assert page(operation)["run_time"] == ""


def test_the_list_has_no_run_time():
    walk(*RUN)
    [row] = api_as(make_admin()).get(URL).json()["results"]
    assert not {"run_time", "started_at", "finished_at"} & set(row)


def test_a_late_reject_names_the_reject_and_the_state(world):
    admin = make_admin()
    operation = create(admin, [env_target(world.envs["A1-prod"])], "late")
    set_state(Operation.objects.filter(pk=operation.pk), S.REJECTED)
    said = page(operation, admin)["actions"]["reject"]["reason"]
    assert said == "This operation cannot be rejected. Its status is now: Rejected."
