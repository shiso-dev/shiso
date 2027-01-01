"""Repairs of the Attention list: the note of "Dealt with" is read on the page, an incident of
failed operations leads to them, and what cannot be dealt with says why."""

from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from base.accounts.models import Grant, Role, User
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from fleet.operations import services
from fleet.operations.models import Operation
from workflows.tests.service_control_helpers import one_connection as one_connection

from .test_attention_right import (
    _fresh_settings as _fresh_settings,
)
from .test_attention_right import (
    answer,
    deal_with,
    detail,
    incident_of,
    operation,
)
from .test_planned_stops import Odoo

pytestmark = pytest.mark.django_db
INCIDENTS = "/api/v1/models/monitoring.incident/"


def developer(world: Any, name: str = "dev") -> User:  # noqa: F811
    user = make_user(name)
    Grant.objects.create(user=user, role=Role.objects.get(key="developer"), client=world.a)
    return user


def page(user: User, incident: Any) -> dict[str, Any]:
    response = api_as(user).get(f"{INCIDENTS}{incident.pk}")
    assert response.status_code == 200, response.content
    found: dict[str, Any] = response.json()
    return found


def incident_row(user: User) -> dict[str, Any]:
    (found,) = [row for row in answer(user)["results"] if row["kind"] == "open_incident"]
    result: dict[str, Any] = found
    return result


def test_the_note_is_read_by_who_sees_the_operation_and_a_new_run_empties_it(world):  # noqa: F811
    user = developer(world)
    made = operation("needs_attention", world.envs["A1-stg"])
    assert detail(user, made)["dealt_with_note"] == ""
    assert deal_with(user, made, note=" Done by hand ").status_code == 200
    assert detail(user, made)["dealt_with_note"] == "Done by hand"
    made = services.transition(made, Operation.State.RUNNING, user)
    assert made.dealt_with_note == ""


def test_the_incident_of_failed_operations_leads_to_them(world):  # noqa: F811
    boss, env = make_admin(), world.envs["A1-stg"]
    old = operation("failed", env, ago=1)
    new = operation("failed", env)
    incident = incident_of(new, env)
    type(incident).objects.filter(pk=incident.pk).update(opened_at=old.updated_at)
    links = page(boss, incident)["operations"]
    assert [link["href"] for link in links] == [f"/operations/{new.pk}", f"/operations/{old.pk}"]
    assert all(link["name"] for link in links)
    name = links[0]["name"].removesuffix(f" on {incident.subject}")
    assert incident_row(boss)["detail"].endswith(f" \u00b7 {name}")
    # dealt with, they are still what the incident counted
    assert deal_with(boss, new).status_code == 200
    assert len(page(boss, incident)["operations"]) == 2
    other = incident_of(operation("failed", world.envs["B1-stg"]), env, state="recovered")
    assert page(boss, other)["operations"] is None


def test_more_incidents_of_failed_operations_cost_no_more_queries(world):  # noqa: F811
    boss, needed = make_admin(), []
    for keys in (("A1-stg",), ("A2-stg", "B1-stg", "B1-prod")):
        for key in keys:
            incident_of(operation("failed", world.envs[key]), world.envs[key])
        api = api_as(boss)
        api.get("/api/v1/attention")  # the settings are read once
        with CaptureQueriesContext(connection) as captured:
            assert api.get("/api/v1/attention").status_code == 200
        needed.append(len(captured))
    assert needed[0] == needed[1], needed


def test_what_a_later_good_run_ended_cannot_be_dealt_with_and_says_why(world):  # noqa: F811
    boss, env = make_admin(), world.envs["A1-stg"]
    made = operation("failed", env, ago=2)
    operation("succeeded", env, ago=1)
    why = "A later one succeeded, so it is no longer on Attention."
    shown = detail(boss, made)["actions"]["deal_with"]
    assert (shown["allowed"], shown["reason"]) == (False, why)
    response = deal_with(boss, made)
    assert response.status_code == 409
    assert why in response.content.decode()


@pytest.mark.parametrize("state", ["open", "acknowledged", None])
def test_the_answer_says_that_an_incident_covers_it(world, state):  # noqa: F811
    boss, env = make_admin(), world.envs["A1-stg"]
    made = operation("failed", env)
    if state:
        incident_of(made, env, state=state)
    response = deal_with(boss, made)
    assert response.status_code == 200, response.content
    assert response.json()["covered"] is bool(state)


def test_a_failed_and_a_waiting_operation_say_who_asked(world):  # noqa: F811
    boss = make_admin()
    asker = make_user("anna")
    for state, key in (("failed", "A1-stg"), ("waiting_for_approval", "A2-stg")):
        made = operation(state, world.envs[key], by=asker)
        (found,) = [row for row in answer(boss)["results"] if row["id"] == str(made.pk)]
        assert found["requested_by"] and found["requested_at"]


def test_a_good_restart_of_another_service_ends_no_failed_one(world):  # noqa: F811
    odoo = Odoo(world, "odoo-a.service", "odoo-b.service")
    odoo.did("restart", 1, "odoo-a.service", end=Operation.State.FAILED)
    failed = Operation.objects.get(state=Operation.State.FAILED)
    ended = Operation.objects.filter(Operation.ended(), pk=failed.pk)
    odoo.did("restart", 5, "odoo-b.service")
    Operation.objects.filter(pk=failed.pk).update(updated_at=failed.finished_at)
    assert not ended.exists()
    odoo.did("restart", 9, "odoo-a.service")
    assert ended.exists()
