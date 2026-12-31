"""Who may see, start and stop a backup: every person against every client. A person of one client
never learns that another client's environment has a backup, not from a list, a filter, a count, an
error, the operation, the audit log or Attention."""

from typing import Any

import pytest

from backup.models import Backup
from base.audit.models import AuditEvent
from base.tests.authority_helpers import api_as, grant, make_user
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import make_admin
from fleet.operations.models import Operation
from fleet.tests.agents_helpers import make_agent
from workflows.tests.long_job_helpers import OTHER_RUN
from workflows.tests.service_control_helpers import host
from workflows.tests.service_control_helpers import one_connection as one_connection

from .backup_helpers import KEY, begin, body, finished, odoo, start, take, whole

pytestmark = pytest.mark.django_db
BACKUPS = "/api/v1/models/backup.backup/"
OPERATIONS = "/api/v1/models/operations.operation/"
# person -> (client A, client B): what they may do with its production environment
MAY = {
    "administrator": ("take", "take"),
    "operations of A": ("take", "nothing"),
    "developer of A": ("see", "nothing"),  # takes them outside production, see below
    "consultant of A": ("see", "nothing"),
    "operations of B": ("nothing", "take"),
    "nobody": ("nothing", "nothing"),
}
CELLS = [(who, side) for who in MAY for side in ("a", "b")]


@pytest.fixture
def servers(world: Any, monkeypatch: Any) -> Any:
    monkeypatch.setattr("workflows.activities.ANSWER_SECONDS", 0)
    odoo([world.envs["A1-prod"]], "odoo-a.service")
    odoo([world.envs["B1-prod"]], "odoo-b.service")
    return world


def person(who: str, world: Any) -> Any:
    if who == "administrator":
        return make_admin("admin-under-test")
    user = make_user(who.replace(" ", "-"))
    if who != "nobody":
        role, _, side = who.partition(" of ")
        role = "functional_consultant" if role == "consultant" else role
        grant(user, role, client=world.a if side == "A" else world.b)
    return user


def cell(who: str, side: str, world: Any) -> tuple[Any, Any, str]:
    env = world.envs["A1-prod" if side == "a" else "B1-prod"]
    return person(who, world), env, MAY[who][side == "b"]


@pytest.mark.parametrize(("who", "side"), CELLS)
def test_list_detail_filters_and_counts(servers, who, side):
    user, env, may = cell(who, side, servers)
    boss = make_admin()
    operation = whole(boss, env)
    row = Backup.objects.get()
    api = api_as(user)
    seen = may != "nothing"
    for query in (
        "", f"?environment={env.pk}", f"?client={env.client_id}", f"?project={env.project_id}",
        f"?operation={operation.pk}", f"?search={row.database_name}", "?state=captured",
    ):  # fmt: skip
        answer = api.get(BACKUPS + query)
        if answer.status_code == 200:
            assert answer.json()["count"] == len(answer.json()["results"]) == int(seen), query
        else:
            assert not seen and answer.status_code == 403
    assert (api.get(f"{BACKUPS}{row.pk}").status_code == 200) == seen
    assert api.get(f"{BACKUPS}?operation=x").status_code in (200, 400, 403)
    # one that is there and one that is not read the same
    if not seen:
        there, not_there = api.get(f"{BACKUPS}{row.pk}"), api.get(f"{BACKUPS}{row.pk + 999}")
        assert (there.status_code, there.data) == (not_there.status_code, not_there.data)


@pytest.mark.parametrize(("who", "side"), CELLS)
def test_start(servers, who, side):
    user, env, may = cell(who, side, servers)
    api = api_as(user)
    said = api.post(OPERATIONS, body(env), format="json", headers={"Idempotency-Key": "k"})
    assert (said.status_code == 202) == (may == "take"), said.data
    if may == "see":
        assert said.status_code == 403 and "backup" in str(said.data)
    if may == "nothing":  # the words of an environment that is not there
        gone = {**body(env), "targets": [{"type": "environment", "id": 10**9}]}
        other = api.post(OPERATIONS, gone, format="json", headers={"Idempotency-Key": "k2"})
        assert (said.status_code, said.data) == (other.status_code, other.data)
    assert Operation.objects.filter(action_type=KEY).exists() == (may == "take")


def test_a_developer_takes_one_outside_production(servers):
    odoo([servers.envs["A1-stg"]], "staging.service")
    api = api_as(person("developer of A", servers))
    said = api.post(
        OPERATIONS, body(servers.envs["A1-stg"]), format="json", headers={"Idempotency-Key": "k"}
    )
    assert said.status_code == 202, said.data


@pytest.mark.parametrize(("who", "side"), CELLS)
def test_operation_and_cancel(servers, who, side):
    user, env, may = cell(who, side, servers)
    operation = take(make_admin(), env)
    start(operation, begin(operation)[0])
    api = api_as(user)
    seen = api.get(f"{OPERATIONS}{operation.pk}").status_code == 200
    assert seen == (may != "nothing")
    said = api.post(
        f"{OPERATIONS}{operation.pk}/actions/cancel", {"reason": "Odoo is slow"}, format="json"
    )
    assert (said.status_code == 200) == (may == "take"), said.data
    operation.refresh_from_db()
    assert operation.state == ("canceling" if may == "take" else "running")
    assert Backup.objects.get().state == Backup.State.RUNNING


@pytest.mark.parametrize("who", MAY)
@pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
def test_nobody_writes_a_backup(servers, who, method):
    whole(make_admin(), servers.envs["A1-prod"])
    row = Backup.objects.get()
    api = api_as(person(who, servers))
    address = BACKUPS if method == "post" else f"{BACKUPS}{row.pk}"
    said = getattr(api, method)(address, {"state": "usable", "complete": True}, format="json")
    # 404 is for whoever does not see the backup; the address itself is there
    assert api.get(BACKUPS).status_code in (200, 403)
    assert said.status_code in (403, 404, 405)
    row.refresh_from_db()
    assert row.state == Backup.State.CAPTURED


@pytest.mark.parametrize(("who", "side"), CELLS)
def test_attention_and_the_audit_log(servers, who, side):
    user, env, may = cell(who, side, servers)
    whole(make_admin(), env, finished(other_run=OTHER_RUN, other_cursor="s=1;i=11"))
    api = api_as(user)
    rows = [
        r for r in api.get("/api/v1/attention").json()["results"] if r["kind"] == "foreign_backup"
    ]
    assert len(rows) == int(may != "nothing")
    database_ = Backup.objects.get().database
    assert database_ is not None
    server = database_.host.name
    for row in rows:  # a server can hold other clients too: its name is for who looks after servers
        assert (server in row["label"]) == (who == "administrator")
    event = AuditEvent.objects.get(action="backup.not_started_by_shiso")
    assert event.client_id == env.client_id
    history = api.get(
        f"/api/v1/operations/{Operation.objects.get(action_type=KEY).pk}/audit-events"
    )
    if who == "administrator":
        assert server in str(history.json())
    else:
        assert history.status_code == 403
    log = api.get("/api/v1/models/audit.auditevent/")
    assert log.status_code == 200 if who == "administrator" else log.status_code == 403


def test_a_service_that_two_clients_share_is_refused_without_a_name(servers):
    """The backup of one would hold the service of the other, who then learns of it."""
    a, b = servers.envs["A1-stg"], servers.envs["B1-stg"]
    odoo([a, b], "shared.service")
    user = person("operations of A", servers)
    said = api_as(user).post(OPERATIONS, body(a), format="json", headers={"Idempotency-Key": "k"})
    assert said.status_code == 400
    for name in ("B1", "shared.service", f"db-{b.name}"):
        assert name not in str(said.data)


def test_a_database_that_nobody_can_place_is_refused_without_a_name(servers):
    env = servers.envs["A1-stg"]
    runtime = odoo([env], "whose.service")
    runtime.relations_out.filter(kind="serves").update(basis="unconfirmed")
    said = api_as(make_admin()).post(
        OPERATIONS, body(env), format="json", headers={"Idempotency-Key": "k"}
    )
    assert said.status_code == 400 and "whose.service" not in str(said.data)


def test_a_backup_on_the_same_server_says_nothing_to_the_other_client(servers):
    on = host()
    make_agent(host=on)
    a, b = servers.envs["A1-stg"], servers.envs["B1-stg"]
    odoo([a], "one.service", on)
    odoo([b], "two.service", on)
    first = take(make_admin(), a)
    start(first, begin(first)[0])
    user = person("operations of B", servers)
    second = take(user, b, "k2")
    assert begin(second) == [{"wait": True}]  # one job after another on a server
    text = str(api_as(user).get(f"{OPERATIONS}{second.pk}").data)
    assert "Waiting for another job on the server." in text
    assert "one.service" not in text and str(first.pk) not in text and on.name not in text
