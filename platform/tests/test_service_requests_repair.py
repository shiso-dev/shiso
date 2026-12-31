"""Requests and the planned stop: a server with a slow clock, the time up to a start, a start that
did not succeed, what one reason may hold, one waiting request for each person, and what the pass
and the list cost."""

# ruff: noqa: F811
import threading
from functools import partial
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext

from base.accounts.authority import AuthorityContext
from base.tenancy.models import Environment
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tests.operations_helpers import env_target
from fleet.operations import approvals, services
from fleet.operations.models import Operation
from monitoring import planned_stops
from monitoring.tests.alerts_helpers import evaluate_at, incidents, minute, put_env
from monitoring.tests.test_planned_stops import BAD, DOWN_ALARMS, UP, Odoo
from tests.test_service_requests import URL, Team
from workflows.tests.service_control_helpers import make_runtime
from workflows.tests.service_control_helpers import one_connection as one_connection

pytestmark = pytest.mark.django_db
S = Operation.State
RESTART = "core.service.restart"
THREE_HOURS = 180


@pytest.fixture
def team(world) -> Team:
    return Team(world)


def slow_clock(odoo: Odoo, first: int, last: int, values: dict[str, int]) -> None:
    for i in range(first, last + 1):
        put_env(odoo.env, i, agent_at=minute(i - THREE_HOURS), **values)
        evaluate_at(i)


def test_a_server_whose_clock_is_slow_cannot_hide_an_outage(world):
    odoo = Odoo(world)
    odoo.did("stop", 0)
    slow_clock(odoo, 6, 8, UP)  # started on the server by hand
    slow_clock(odoo, 9, 12, BAD)
    assert odoo.alarms() == DOWN_ALARMS


def test_samples_from_before_the_end_of_a_start_raise_no_alarm(world):
    odoo = Odoo(world)
    odoo.did("stop", 0)
    odoo.samples(1, 3, BAD)
    odoo.did("start", 4)
    odoo.samples(4, 5, BAD)  # taken before the start ended, one of them late
    assert odoo.alarms() == []
    odoo.samples(6, 7, BAD)
    assert odoo.alarms() == []  # not yet the usual number of samples
    odoo.samples(8, 8, BAD)
    assert odoo.alarms() == DOWN_ALARMS


@pytest.mark.parametrize("verb", ["start", "restart"])
def test_later_starts_do_not_move_the_border(world, verb):
    odoo = Odoo(world)
    odoo.did("stop", 0)
    odoo.did(verb, 1)
    odoo.samples(1, 2, BAD)
    odoo.did("start", 3)
    odoo.samples(3, 4, BAD)
    assert odoo.alarms() == []
    odoo.did("start", 5)
    odoo.samples(5, 5, BAD)
    assert odoo.alarms() == DOWN_ALARMS


def test_a_restart_without_a_stop_before_it_changes_nothing(world):
    odoo = Odoo(world)
    odoo.did("restart", 0)
    odoo.samples(1, 3, BAD)
    assert odoo.alarms() == DOWN_ALARMS


def test_the_border_is_shisos_clock(world):
    odoo = Odoo(world)
    odoo.did("stop", 0)
    odoo.did("start", 2)
    slow_clock(odoo, 1, 3, BAD)
    assert odoo.alarms() == []
    slow_clock(odoo, 4, 6, BAD)
    assert odoo.alarms() == DOWN_ALARMS


def test_an_open_alarm_is_judged_on_through_a_start(world):
    odoo = Odoo(world)
    odoo.samples(0, 3, BAD)
    before = incidents("service_down", environment=odoo.env).get()
    odoo.did("stop", 3)
    odoo.did("start", 4)
    odoo.samples(4, 4, BAD)
    after = incidents("service_down", environment=odoo.env).get()
    assert (after.pk, after.state) == (before.pk, "open") and after.count > before.count


@pytest.mark.parametrize("verb", ["start", "restart"])
@pytest.mark.parametrize("end", [S.FAILED, S.NEEDS_ATTENTION])
def test_a_start_that_ran_ends_the_quiet_time_whatever_became_of_it(world, verb, end):
    odoo = Odoo(world)
    odoo.did("stop", 0)
    odoo.did(verb, 1, end=end)
    if end == S.NEEDS_ATTENTION:  # it has no end yet
        Operation.objects.filter(state=end).update(finished_at=None)
    odoo.samples(2, 4, BAD)
    assert odoo.alarms() == DOWN_ALARMS


def test_a_start_that_never_ran_leaves_the_stop_quiet(world):
    odoo = Odoo(world)
    odoo.did("stop", 0)
    odoo.did("start", 1, end=S.FAILED)
    Operation.objects.filter(state=S.FAILED).update(started_at=None, finished_at=None)
    odoo.samples(2, 4, BAD)
    assert odoo.alarms() == []


def never_stopped(world: Any, host: Any, number: int) -> list[Environment]:
    found = []
    for i in range(number):
        env = Environment.objects.create(
            project=world.a1, client=world.a, name=f"N{number}-{i}", kind="staging"
        )
        make_runtime(host, f"odoo-n{number}-{i}.service", [env])
        found.append(env)
    return found


def queries(work: Any) -> int:
    with CaptureQueriesContext(connection) as found:
        work()
    return len(found)


def test_the_stops_cost_the_same_for_many_environments_that_never_stopped(world):
    odoo = Odoo(world)
    one, ten = never_stopped(world, odoo.host, 1), never_stopped(world, odoo.host, 10)
    odoo.did("stop", 0)
    costs = [queries(partial(planned_stops.planned_stops, e, minute(5))) for e in (one, ten)]
    assert costs[0] == costs[1]


def test_the_list_costs_the_same_for_many_finished_requests(team):
    consultant = team.person("fc", "consultant")
    reader = api_as(team.person("dev", "developer"))

    def finished(number: int) -> int:
        for _ in range(number):
            services.transition(team.request(consultant), S.CANCELED)
        assert reader.get(URL).status_code == 200  # what is read once is read now
        return queries(lambda: reader.get(URL))

    assert finished(1) == finished(9)


def test_only_who_reaches_the_target_is_asked_who_can_answer(team):
    near = team.person("dev", "developer")
    far = team.person("far", "developer", client=team.world.b)
    targets = [env_target(team.envs["stg"])]
    found = {ctx.user_id for ctx in approvals.candidates(True, RESTART, (), targets)}
    assert near.pk in found and far.pk not in found


def test_a_request_whose_action_is_gone_is_refused_and_not_an_error(team):
    ctx = approvals.approval_context(make_admin())
    targets = [env_target(team.envs["stg"])]
    assert approvals.may_answer(ctx, True, "gone.action", targets, []) is False
    assert approvals.candidates(True, "gone.action", (), targets) == []
    assert isinstance(ctx, AuthorityContext)


@pytest.mark.parametrize("text", ["a\tb", "a\x1bb", "a\x7fb", "a\x85b", "a‮b", "a⁦b"])
def test_a_reason_with_a_character_that_misleads_is_refused(text):
    with pytest.raises(ValidationError, match="plain text"):
        services._extras(RESTART, text, None)


def test_a_reason_is_stripped_and_keeps_its_line_breaks():
    assert services._extras(RESTART, "  first\r\nsecond \n", None) == {"reason": "first\r\nsecond"}
    assert services._extras(RESTART, "  \n  ", None) == {}


def test_a_person_has_one_waiting_request_for_the_same_thing(team):
    consultant = team.person("fc", "consultant")
    first = team.ask(consultant, key="one")
    assert first.status_code == 202, first.content
    second = team.ask(consultant, key="two")
    assert second.status_code == 409, second.content
    assert second.json()["detail"] == "A restart is waiting for approval."
    again = team.ask(consultant, key="one")
    assert (again.status_code, again.json()["id"]) == (202, first.json()["id"])  # a replay
    assert team.ask(consultant, verb="stop").status_code == 202
    assert team.ask(consultant, env="dev").status_code == 202
    assert team.ask(team.person("fc2", "consultant")).status_code == 202
    services.transition(Operation.objects.get(pk=first.json()["id"]), S.CANCELED)
    assert team.ask(consultant, key="three").status_code == 202


@pytest.mark.django_db(transaction=True)
def test_two_posts_at_once_make_one_waiting_request(team, monkeypatch):
    consultant = team.person("fc", "consultant")
    both, together = threading.Barrier(2), threading.Barrier(2)
    real, statuses = services.audit_client, []

    def held(operation: Operation) -> Any:
        """Holds a post between the question and its commit until the other one is there, too."""
        try:
            together.wait(timeout=3)
        except threading.BrokenBarrierError:  # the other one waits for this one's commit
            pass
        return real(operation)

    monkeypatch.setattr(services, "audit_client", held)

    def post(key: str) -> None:
        both.wait()
        try:
            statuses.append(team.ask(consultant, key=key).status_code)
        finally:
            connection.close()

    threads = [threading.Thread(target=post, args=(key,)) for key in ("one", "two")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert sorted(statuses) == [202, 409]
