"""What Attention holds: one row for one problem, an end for a failed operation, and the number in
the header (`mine=true`): urgent rows and the approvals this person may decide."""

import uuid
from datetime import datetime, timedelta
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from base.accounts.models import Grant, PersonCapability, Role, User
from base.accounts.permission_keys import RESTART_SERVICE
from base.audit.models import AuditEvent
from base.configuration.values import forget
from base.shell_parts import URGENT
from base.tenancy.models import Environment
from base.tests.approvals_helpers import allow
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from fleet.operations import services
from fleet.operations.models import Operation, OperationTarget, PlanRevision, ResourceLease
from fleet.tests.agents_helpers import make_host
from fleet.tests.operations_helpers import set_state
from fleet.tests.test_approver_differs import switch
from monitoring.tests.alerts_helpers import T0, evaluate_at, incidents, make_incident, prepare
from shiso import attention

from .test_attention_counts_once import every_kind as every_kind  # noqa: F401
from .test_attention_counts_once import numbers
from .test_attention_counts_once import people as people

pytestmark = pytest.mark.django_db
OPERATIONS = "/api/v1/models/operations.operation/"
RESTART = "core.service.restart"


@pytest.fixture(autouse=True)
def _fresh_settings():
    forget()
    yield
    forget()


def operation(
    state: str,
    *environments: Environment,
    action: str = "noop.echo",
    by: User | None = None,
    ago: float = 0,
) -> Operation:
    """An operation as a request leaves it (targets and plan), `ago` hours old."""
    targets = [{"type": "environment", "id": env.pk} for env in environments]
    made = Operation.objects.create(
        principal=by or make_user("requester"), action_type=action, action_version=1,
        idempotency_key=uuid.uuid4().hex, request_hash="x", targets=targets,
    )  # fmt: skip
    for env in environments:
        OperationTarget.objects.create(
            operation=made, target_environment=env, client_id=env.client_id
        )
    content = {"targets": targets, "arguments": {}, "effects": []}
    PlanRevision.objects.create(operation=made, number=1, content=content, digest="x" * 64)
    at = timezone.now() - timedelta(hours=ago)
    set_state(
        Operation.objects.filter(pk=made.pk),
        state,
        created_at=at,
        updated_at=at,
        started_at=at,
        finished_at=at,
    )
    made.refresh_from_db()
    return made


def incident_of(failed: Operation, env: Environment, **fields: Any) -> Any:
    """The "operation failed" incident as the evaluator dates it: from the failure on."""
    at = failed.updated_at
    return make_incident(
        environment=env, event_type="operation_failed", opened_at=at, last_seen_at=at, **fields
    )


def answer(user: User, **query: Any) -> dict[str, Any]:
    response = api_as(user).get("/api/v1/attention", {"page_size": 100, **query})
    assert response.status_code == 200, response.content
    found: dict[str, Any] = response.json()
    assert found["next"] is None
    return found


def rows(user: User, **query: Any) -> set[tuple[str, str]]:
    return {(row["kind"], row["id"]) for row in answer(user, **query)["results"]}


def of(user: User, *kinds: str) -> set[tuple[str, str]]:
    return {row for row in rows(user) if row[0] in kinds}


def row(kind: str, record: Any) -> tuple[str, str]:
    return kind, str(record.pk)


def environment(world: Any, name: str) -> Environment:
    project = world.a1
    return Environment.objects.create(
        project=project, client=project.client, name=name, kind="staging"
    )


def detail(user: User, made: Operation) -> dict[str, Any]:
    response = api_as(user).get(f"{OPERATIONS}{made.pk}")
    assert response.status_code == 200, response.content
    found: dict[str, Any] = response.json()
    return found


def deal_with(user: User, made: Operation, **body: Any) -> Any:
    return api_as(user).post(f"{OPERATIONS}{made.pk}/actions/deal_with", body, format="json")


# --- one problem, one row ------------------------------------------------------------------------


def test_an_incident_on_a_server_stands_instead_of_the_offline_row(world):  # noqa: F811
    boss = make_admin()
    hosts = {name: make_host(name, enrolled=True) for name in ("open", "taken", "over", "disk")}
    found = {
        name: make_incident(host=hosts[name], event_type="agent_offline", **fields)
        for name, fields in (
            ("open", {}),
            ("taken", {"state": "acknowledged"}),
            ("over", {"state": "recovered"}),
        )
    }
    other = make_incident(host=hosts["disk"], event_type="disk_usage_high")
    assert of(boss, "offline_host", "open_incident") == {
        row("open_incident", found["open"]),
        row("offline_host", hosts["over"]),
        row("offline_host", hosts["disk"]),
        row("open_incident", other),
    }
    # a server's incident is for administrators: who sees the server only keeps its row
    scans = make_user("scans")
    Grant.objects.create(user=scans, role=Role.objects.get(key="operations"), client=world.a)
    PersonCapability.objects.create(user=scans, capability="discover_hosts", level="all")
    assert of(scans, "offline_host", "open_incident") == {
        row("offline_host", host) for host in hosts.values()
    }


def test_an_incident_of_failed_operations_stands_instead_of_their_rows(world):  # noqa: F811
    boss = make_admin()
    envs = world.envs
    before = numbers(boss)
    failed = {
        key: operation("failed", envs[key])
        for key in ("A1-stg", "A2-stg", "B1-stg", "B1-prod", "A1-prod")
    }
    incident = incident_of(failed["A1-stg"], envs["A1-stg"])
    incident_of(failed["A2-stg"], envs["A2-stg"], state="acknowledged")
    incident_of(failed["B1-stg"], envs["B1-stg"], state="recovered")
    down = make_incident(environment=envs["B1-prod"])  # another rule
    assert of(boss, "failed_operation", "open_incident") == {
        row("open_incident", incident),
        row("open_incident", down),
        *(row("failed_operation", failed[key]) for key in ("B1-stg", "B1-prod", "A1-prod")),
    }
    # the numbers on the clients leave out the same rows
    added = {client: number - before[client] for client, number in numbers(boss).items()}
    assert added == {world.a.pk: 2, world.b.pk: 3}
    # no permission shows the operations of an environment without its incidents: without
    # "view_inventory" neither is there (a server above has the person who sees no incidents)
    blind = make_user("no-incidents")
    Grant.objects.create(user=blind, role=Role.objects.get(key="developer"), client=world.a)
    for capability in ("view_inventory", "receive_alerts"):
        PersonCapability.objects.create(user=blind, capability=capability, level="none")
    assert of(blind, "failed_operation", "open_incident") == set()


# --- the end of a failed operation ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("state", "kind"),
    [("failed", "failed_operation"), ("needs_attention", "operation_needs_attention")],
)
def test_only_a_later_good_one_of_the_same_kind_on_the_same_targets_ends_it(
    world,  # noqa: F811
    state,
    kind,
):
    boss = make_admin()
    names = ("good", "earlier", "here", "there", "kind", "canceled", "one", "two", "both", "too")
    env = {name: environment(world, name) for name in names}
    stays = {}
    before = numbers(boss)[world.a.pk]

    operation(state, env["good"], ago=3)
    operation("succeeded", env["good"], ago=2)
    operation(state, env["both"], env["too"], ago=3)
    operation("succeeded", env["both"], env["too"], ago=2)

    operation("succeeded", env["earlier"], ago=3)
    stays["the good one was earlier"] = operation(state, env["earlier"], ago=2)
    stays["good elsewhere"] = operation(state, env["here"], ago=3)
    operation("succeeded", env["there"], ago=2)
    stays["good of another kind"] = operation(state, env["kind"], ago=3)
    operation("succeeded", env["kind"], action=RESTART, ago=2)
    stays["later one cancelled"] = operation(state, env["canceled"], ago=3)
    operation("canceled", env["canceled"], ago=2)
    stays["one of two targets is good"] = operation(state, env["one"], env["two"], ago=3)
    operation("succeeded", env["one"], ago=2)

    assert of(boss, kind) == {row(kind, made) for made in stays.values()}
    assert numbers(boss)[world.a.pk] - before == len(stays)


@pytest.mark.parametrize("state", ["failed", "needs_attention"])
def test_dealt_with_takes_it_off_the_list_and_changes_nothing_else(world, state):  # noqa: F811
    boss = make_admin()
    made = operation(state, world.envs["A1-stg"])
    now = timezone.now()
    lease = ResourceLease.objects.create(
        resource="environment:1", operation=made, generation=1,
        acquired_at=now, expires_at=now + timedelta(hours=1),
    )  # fmt: skip
    shown = detail(boss, made)
    assert shown["actions"]["deal_with"]["allowed"] is True
    assert (shown["dealt_with_at"], shown["dealt_with_by"]) == (None, None)
    listed = {key for key in rows(boss) if key[1] == str(made.pk)}
    assert len(listed) == 1

    response = deal_with(boss, made, note="Restarted by hand on the server")
    assert response.status_code == 200, response.content
    shown = response.json()
    assert shown["dealt_with_at"] and shown["dealt_with_by"]
    assert shown["state"] == state
    assert shown["actions"]["deal_with"]["allowed"] is False
    assert not rows(boss) & listed
    lease.refresh_from_db()
    assert lease.released_at is None
    assert any(
        str(made.pk) in str(event) and "Restarted by hand on the server" in str(event)
        for event in AuditEvent.objects.values()
    )

    assert deal_with(boss, made).status_code == 409  # a second time
    assert detail(boss, made)["dealt_with_at"] == shown["dealt_with_at"]


def test_dealt_with_is_for_whoever_may_request_the_operation_there(world):  # noqa: F811
    people = {"administrator": make_admin()}
    for role in ("developer", "operations", "functional_consultant"):
        people[role] = make_user(role)
        Grant.objects.create(user=people[role], role=Role.objects.get(key=role), client=world.a)
    stranger = make_user("of-b")
    Grant.objects.create(user=stranger, role=Role.objects.get(key="developer"), client=world.b)
    # a developer restarts outside production only
    for who, user in people.items():
        for key in ("A1-stg", "A1-prod"):
            made = operation("failed", world.envs[key], action=RESTART)
            may = not (who == "developer" and key == "A1-prod")
            if who == "functional_consultant":  # as the role stands when this runs
                may = services.holds_capability(user, RESTART_SERVICE, RESTART, made.targets)
            assert detail(user, made)["actions"]["deal_with"]["allowed"] is may, (who, key)
            assert deal_with(stranger, made).status_code == 404
            status = deal_with(user, made).status_code
            assert status == (200 if may else 403), (who, key, status)
            assert (detail(people["administrator"], made)["dealt_with_at"] is not None) is may
    for state in ("waiting_for_approval", "succeeded"):
        made = operation(state, world.envs["A1-stg"])
        boss = people["administrator"]
        assert detail(boss, made)["actions"]["deal_with"]["allowed"] is False
        assert deal_with(boss, made).status_code == 409


def test_dealt_with_ends_the_incident_and_it_stays_ended(world):  # noqa: F811
    prepare()
    boss = make_admin()
    made = operation("failed", world.envs["A1-stg"], ago=0.05)

    def judge(at: datetime) -> None:  # `evaluate_at` counts minutes from `T0`
        evaluate_at(int((at - T0) / timedelta(minutes=1)))

    judge(made.updated_at)  # a rule of one failed sample opens in the minute of the failure
    incident = incidents("operation_failed").get()
    ours = {row("failed_operation", made), row("open_incident", incident)}
    assert rows(boss) & ours == {row("open_incident", incident)}
    assert deal_with(boss, made).status_code == 200
    judge(timezone.now() + timedelta(minutes=1))  # and it does not open again
    assert [found.state for found in incidents("operation_failed")] == ["recovered"]
    assert not rows(boss) & ours


# --- the number ----------------------------------------------------------------------------------


@pytest.mark.parametrize("who", ["administrator", "operations", "developer", "person of a project"])
def test_mine_is_the_urgent_rows_and_the_approvals_this_person_may_decide(
    every_kind,  # noqa: F811
    people,  # noqa: F811
    who,
):
    allow("operations")
    user = people[who]
    asked = operation("waiting_for_approval", every_kind.envs["A1-stg"])
    everything = answer(user)["results"]
    mine = answer(user, mine="true")
    expected = {
        (item["kind"], item["id"])
        for item in everything
        if attention.KIND[item["kind"]].urgency == URGENT
        or (
            item["kind"] == "waiting_for_approval"
            and detail(user, Operation.objects.get(pk=item["id"]))["actions"]["approve"]["allowed"]
        )
    }
    assert {(item["kind"], item["id"]) for item in mine["results"]} == expected
    assert mine["count"] == len(expected)
    assert 0 < len(expected) < len(everything)
    decides = who in ("administrator", "operations")
    assert (row("waiting_for_approval", asked) in expected) is decides


def test_my_own_request_is_not_mine_to_decide_when_somebody_else_must(world):  # noqa: F811
    boss = make_admin()
    waiting = make_host()  # a row that is neither urgent nor an approval
    own = row(
        "waiting_for_approval", operation("waiting_for_approval", world.envs["A1-stg"], by=boss)
    )
    assert own in rows(boss, mine="true")
    assert row("pending_host", waiting) not in rows(boss, mine="true")
    switch(True)
    assert own not in rows(boss, mine="true")
    assert own in rows(boss)


def test_the_number_costs_no_more_queries_with_more_rows(world):  # noqa: F811
    boss = make_admin()
    waiting = make_host()
    queries, counted = [], []
    made = 0
    for total in (3, 12):
        while made < total:
            env = environment(world, f"n{made}")
            operation("waiting_for_approval", env)
            operation("failed", env, ago=3)
            operation("succeeded", env, ago=2)
            incident_of(operation("failed", env, ago=1), env)
            made += 1
        answer(boss, mine="true")  # the settings are read once for many requests
        with CaptureQueriesContext(connection) as captured:
            found = answer(boss, mine="true")
        queries.append(len(captured))
        counted.append(found["count"])
        assert ("pending_host", str(waiting.pk)) not in {
            (item["kind"], item["id"]) for item in found["results"]
        }
    assert counted == [6, 24]  # an approval and an incident for each environment
    assert queries[0] == queries[1]
