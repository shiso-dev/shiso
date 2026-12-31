"""An action's own Plan rows that fail leave the operation's page and Cancel working, and a
refused "Revise" leaves an audit row."""

import json
import logging
from typing import Any

import pytest
from django.db import connection

from base.audit.models import AuditEvent
from base.tests.invitations_grants_helpers import api_as
from fleet.operations.models import Operation
from fleet.service_control import planning

from .shared_plan_helpers import KEY, OTHER_ID, URL, Shared, change, read, restate

pytestmark = pytest.mark.django_db

LOGGER = "fleet.operations.plan_view"
INCOMPLETE = (
    "SHISO cannot show all details of this plan. Look at Technical details before you approve."
)
NOTICE = {
    "what": INCOMPLETE,
    "file": "",
    "before": "",
    "after": "",
    "what_look": {"tone": "warning", "icon": "warning"},
}


def broken(effects: Any, viewer: Any) -> list[dict[str, Any]]:
    raise KeyError("unexpected")


def broken_query(effects: Any, viewer: Any) -> list[dict[str, Any]]:
    with connection.cursor() as cursor:
        cursor.execute("select * from no_such_table")
    return []


@pytest.fixture
def world(monkeypatch) -> Shared:
    world = Shared(monkeypatch)
    world.action(rows=broken)
    world.box = [change(world.stg)]
    return world


def post(user: Any, operation: Operation, verb: str, body: Any, key: str | None) -> Any:
    headers: dict[str, Any] = {"HTTP_IDEMPOTENCY_KEY": key} if key else {}
    url = f"{URL}{operation.pk}/actions/{verb}"
    return api_as(user).post(url, body, format="json", **headers)


@pytest.mark.parametrize("rows", [broken, broken_query])
def test_rows_that_raise_show_the_general_shape_and_are_logged(world, caplog, rows):
    world.action(rows=rows)
    operation = world.create(world.stg)
    caplog.clear()
    found = read(world.boss, operation)["plan_rows"]
    assert found == [
        NOTICE,
        {
            "what": "Release in use",
            "file": f"/opt/shiso/envs/{world.stg.pk}/current",
            "before": "20261220-1",
            "after": "20261224-2",
        },
    ]
    logged = [r for r in caplog.records if r.name == LOGGER]
    assert [r.levelno for r in logged] == [logging.ERROR]
    assert KEY in logged[0].getMessage()
    assert "20261224-2" not in logged[0].getMessage()


def test_a_restart_of_two_services_says_first_that_the_plan_is_incomplete(world, monkeypatch):
    operation = world.create(world.stg)
    restate(
        operation,
        [
            {"effect": "agent_task", "step_id": step, "args": {"unit": unit}}
            for step, unit in (("step-1", "odoo18.service"), ("step-2", "odoo19.service"))
        ],
    )
    Operation.objects.filter(pk=operation.pk).update(action_type="core.service.restart")
    monkeypatch.setattr(planning, "rows", broken)
    found = read(world.boss, operation)["plan_rows"]
    assert found[0] == NOTICE
    assert [row["what"] for row in found[1:]] == ["Restart service", "Restart service"]


@pytest.mark.parametrize(("rows", "key"), [(broken, None), (broken_query, "cancel-1")])
def test_cancel_still_works_when_rows_raise(world, rows, key):
    world.action(rows=rows)
    operation = world.create(world.stg)
    response = post(world.boss, operation, "cancel", {"reason": "not needed"}, key)
    assert response.status_code == 200, response.content
    assert Operation.objects.get(pk=operation.pk).state == "canceled"


def test_the_general_shape_still_hides_an_environment_the_reader_may_not_see(world):
    rita = world.person("rita", "developer", world.a)
    world.box = [change(world.stg, world.other)]
    page = read(rita, world.create(world.stg))
    assert [row["what"] for row in page["plan_rows"]] == [
        INCOMPLETE,
        "Release in use",
        "Also affects 1 other environment that you cannot see",
    ]
    said = json.dumps(page)
    assert "zulu-box" not in said and str(OTHER_ID) not in said


@pytest.mark.parametrize("key", [None, "revise-1"])
def test_a_refused_revise_leaves_one_audit_row(world, key):
    world.action(capability="restart_service")
    dora = world.person("dora", "developer", world.a)
    operation = world.create(world.stg, dora)
    world.box = [change(world.stg, world.other)]
    response = post(dora, operation, "revise", {}, key)
    assert response.status_code == 403, response.content
    assert operation.plan_revisions.count() == 1
    events = AuditEvent.objects.filter(action="operation.revise_denied")
    assert [(e.outcome, e.actor_id) for e in events] == [("denied", dora.pk)]
