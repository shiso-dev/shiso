"""Whoever reads a plan or a result reads the names of the environments he may see and a count of
the others: never a name or a number of theirs. It is judged when read; the numbers stay stored."""

import json

import pytest

from base.accounts.models import RoleCapability
from base.audit.models import AuditEvent
from base.tests.invitations_grants_helpers import api_as

from .deploy_check_helpers import OTHER_SERVICE, World
from .shared_plan_helpers import URL, Shared, change, read

pytestmark = pytest.mark.django_db


@pytest.fixture
def world(monkeypatch) -> Shared:
    world = Shared(monkeypatch)
    world.action()
    world.box = [change(world.stg, world.other)]
    return world


def no_logs(role: str) -> None:
    rows = RoleCapability.objects.filter(role__key=role, capability="view_logs")
    assert rows.update(level="none") == 1


def rows_of(data) -> str:
    assert data.get("plan_rows"), "the reader gets no rows of the plan"
    return json.dumps(data["plan_rows"])


def everything(user, operation) -> str:
    """What this person can read about the operation."""
    detail = api_as(user).get(f"{URL}{operation.pk}")
    assert detail.status_code == 200, detail.content
    listed = api_as(user).get(URL)
    about = AuditEvent.objects.filter(action__regex=r"^(operation|approval)\.")
    history = list(about.values("detail"))
    return f"{detail.content.decode()} {listed.content.decode()} {history}"


def nothing_of_zulu(world: Shared, text: str) -> None:
    assert "zulu" not in text.lower()
    assert str(world.other.pk) not in text


@pytest.mark.parametrize(
    "role,logs",
    [("developer", True), ("developer", False), ("functional_consultant", True)],
)
def test_a_requester_of_one_client_reads_a_count_of_the_others(world, role, logs):
    if not logs:
        no_logs(role)
    person = world.person("rita", role, world.a)
    operation = world.create(world.stg, person)
    nothing_of_zulu(world, everything(person, operation))
    assert "1 other" in rows_of(read(person, operation))
    stored = operation.plan_revisions.get().content["effects"][0]["shared"]
    assert stored == [world.other.pk], "hidden when read, not when stored"


def test_a_colleague_who_may_not_read_the_plan_gets_no_rows_of_it(world):
    no_logs("developer")
    rita = world.person("rita", "developer", world.a)
    carl = world.person("carl", "developer", world.a)
    operation = world.create(world.stg, rita)
    assert read(rita, operation).get("plan_rows")
    data = read(carl, operation)
    assert not {"plan_rows", "latest_plan", "plan_identifiers"} & set(data)


def test_an_administrator_reads_the_name(world):
    operation = world.create(world.stg)
    assert "zulu-box" in rows_of(read(world.boss, operation))


def test_who_sees_one_of_two_others_reads_its_name_and_a_count(world):
    world.box = [change(world.stg, world.other, world.third)]
    person = world.person("rita", "developer", world.a, world.y)
    operation = world.create(world.stg, person)
    rows = rows_of(read(person, operation))
    assert "yankee-box" in rows and "1 other" in rows
    nothing_of_zulu(world, everything(person, operation))


def test_an_approver_without_view_logs_reads_the_rows_and_no_result(world):
    no_logs("operations")
    operation = world.create(world.stg)
    bob = world.person("bob", "operations", world.a, world.z)
    data = read(bob, operation)
    assert "zulu-box" in rows_of(data)
    assert "result" not in data


def test_an_approver_of_the_target_alone_reads_the_rows_without_names_or_numbers(world):
    no_logs("operations")
    operation = world.create(world.stg)
    ann = world.person("ann", "operations", world.a)
    data = read(ann, operation)
    assert data["actions"]["approve"]["allowed"] is False
    assert "1 other" in rows_of(data)
    nothing_of_zulu(world, everything(ann, operation))


def test_a_person_of_the_other_client_alone_does_not_see_the_operation(world):
    operation = world.create(world.stg)
    person = world.person("zoe", "developer", world.z)
    assert api_as(person).get(f"{URL}{operation.pk}").status_code == 404


def test_a_developer_reads_a_count_in_the_result_of_a_check(monkeypatch):
    server = World(monkeypatch)
    answer = server.answer(shared=[f"service:{OTHER_SERVICE}"], shared_text=["made up"])
    operation, _ = server.check(answer)
    assert read(server.developer(), operation)["result"]["output"]["shared"] == 1
    assert read(server.admin, operation)["result"]["output"]["shared"] == [server.other.pk]
    operation.refresh_from_db()
    assert operation.result is not None
    assert operation.result["output"]["shared"] == [server.other.pk]
