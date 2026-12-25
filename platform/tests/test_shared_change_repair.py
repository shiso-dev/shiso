"""Repairs after the security review of the shared-change approval: a hostile answer, a class that
changes while approving, Revise by who may not ask anew, and lists loading old plan versions."""

import uuid
from typing import Any

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.db.models import Model
from django.http import StreamingHttpResponse
from django.test.utils import CaptureQueriesContext

from base.tenancy.models import Environment
from base.tests.invitations_grants_helpers import api_as
from fleet.operations import approvals
from fleet.operations.models import Operation, PlanRevision

from .shared_plan_helpers import URL, Shared, change, read, restate

pytestmark = pytest.mark.django_db


@pytest.fixture
def world(monkeypatch) -> Shared:
    world = Shared(monkeypatch)
    world.action()
    world.box = [change(world.prod, world.other)]
    return world


def answered(world: Shared, output: dict[str, Any]) -> Operation:
    """An operation that needs attention, with this agent answer stored as the worker does."""
    operation = world.create(world.prod)
    Operation.objects.filter(pk=operation.pk).update(
        state="needs_attention",
        result={"task_id": uuid.uuid4().hex, "type": "noop.marker", "output": output},
    )
    return operation


def nested(levels: int) -> Any:
    value: Any = [1]
    for _ in range(levels):
        value = [{"shared": value}]
    return value


HOSTILE: dict[str, tuple[dict[str, Any], int]] = {
    "text": ({"shared": ["x"]}, 1),
    "object": ({"shared": [{}]}, 1),
    "true": ({"shared": [True]}, 1),
    "huge": ({"shared": [10**30, -(10**30)]}, 2),
    "beyond the protocol": ({"shared": [2**63]}, 1),
    "nested": ({"shared": nested(12)}, 1),
}


@pytest.mark.parametrize("name", HOSTILE)
def test_a_hostile_answer_is_counted_and_the_operation_can_be_closed(world, name):
    output, count = HOSTILE[name]
    operation = answered(world, output)
    assert read(world.boss, operation)["result"]["output"]["shared"] == count
    assert api_as(world.boss).get(URL).status_code == 200
    response = api_as(world.boss).post(
        f"{URL}{operation.pk}/actions/fail",
        {"note": "closed"},
        format="json",
        HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex,
    )
    assert response.status_code == 200, response.content
    assert response.json()["state"] == "failed"


def test_the_numbers_of_environments_the_reader_sees_stay(world):
    seen = [world.dev.pk, world.stg.pk]
    operation = answered(world, {"a": {"shared": seen}, "b": {"shared": [world.dev.pk, True]}})
    output = read(world.boss, operation)["result"]["output"]
    assert output == {"a": {"shared": seen}, "b": {"shared": 2}}


def test_a_thousand_keys_cost_what_one_costs(world):
    def queries(keys: int) -> int:
        operation = answered(world, {"all": [{"shared": [n]} for n in range(1, keys + 1)]})
        read(world.boss, operation)  # what a first request loads once
        with CaptureQueriesContext(connection) as seen:
            read(world.boss, operation)
        print(keys, "keys, queries:", len(seen))
        return len(seen)

    assert queries(1000) == queries(1)


def test_a_class_that_changes_while_approving_never_stores_an_approval_without_a_code(
    world, monkeypatch
):
    world.box = [change(world.prod)]
    operation = world.create(world.prod)
    ann = world.person("ann", "operations", world.a)
    bob = world.person("bob", "operations", world.a)
    assert world.approve(ann, operation).status_code == 200  # queued now
    operation.refresh_from_db()
    real = approvals.check_approve

    def then_development(*args: Any) -> str | None:
        reason = real(*args)
        Environment.objects.filter(pk=world.prod.pk).update(kind="development")
        return reason

    monkeypatch.setattr(approvals, "check_approve", then_development)
    with pytest.raises(ValidationError):
        approvals.approve_operation(bob, operation, 1)
    assert not operation.approvals.filter(approver=bob).exists()


def test_revise_asks_the_right_that_asking_anew_asks(world):
    world.action(capability="restart_service")
    dora = world.person("dora", "developer", world.a)
    world.box = [change(world.stg)]
    operation = world.create(world.stg, dora)
    assert approvals.revise_plan(dora, operation, {}).number == 1  # "Check again"
    world.box = [change(world.stg, after="20261225-1")]
    assert approvals.revise_plan(dora, operation, {}).number == 2
    state = Operation.objects.get(pk=operation.pk).state
    world.box = [change(world.stg, world.other)]
    with pytest.raises(PermissionDenied):
        world.create(world.stg, dora)
    with pytest.raises(PermissionDenied):
        approvals.revise_plan(dora, operation, {})
    assert operation.plan_revisions.count() == 2
    assert Operation.objects.get(pk=operation.pk).state == state


@pytest.mark.parametrize("url", [URL, "/api/v1/exports/operations.Operation"])
def test_a_list_loads_the_newest_plan_version_only(world, monkeypatch, url):
    for _ in range(2):
        operation = world.create(world.prod)
        restate(operation, [change(world.prod, after="2")])
        restate(operation, [change(world.prod, after="3")])
    loaded: list[int] = []
    real = vars(Model)["from_db"].__func__

    def from_db(cls: Any, *args: Any) -> Any:
        row = real(cls, *args)
        loaded.append(row.number)
        return row

    monkeypatch.setattr(PlanRevision, "from_db", classmethod(from_db))
    with CaptureQueriesContext(connection) as seen:
        response = api_as(world.boss).get(url)
        assert response.status_code == 200
        if isinstance(response, StreamingHttpResponse):
            b"".join(response)
    print(url, "queries:", len(seen))
    assert loaded == [3, 3]
