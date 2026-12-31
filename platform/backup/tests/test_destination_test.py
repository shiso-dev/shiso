""" "Test from the server" of a backup destination (`backup.destination.test`): who may start it,
which destination and which job, what its job is told, and where the storage's login never shows."""

import json
import logging
from typing import Any

import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from base.accounts.models import PersonCapability, User
from base.audit.models import AuditEvent
from base.backup_storage.models import Destination
from base.tenancy.models import Environment
from base.tests.agents_helpers import AgentClient
from base.tests.authority_helpers import api_as, grant, make_user
from base.tests.authority_helpers import world as world
from base.tests.backup_storage_helpers import names as names
from base.tests.invitations_grants_helpers import make_admin
from base.tests.test_backup_storage_security import _roles, everything_stored
from base.vault import services as vault
from fleet.agents import steps
from fleet.agents.models import AgentTask
from fleet.operations import leases, services
from fleet.operations.models import Operation
from fleet.tests.agents_helpers import make_agent
from workflows import activities
from workflows.tests.long_job_helpers import RUN, answer, started, state, tell
from workflows.tests.service_control_helpers import host
from workflows.tests.service_control_helpers import one_connection as one_connection

from .backup_helpers import odoo

pytestmark = pytest.mark.django_db
__all__ = ["_roles"]  # a fixture
KEY = "backup.destination.test"
KEY_ID, SECRET = "PLANTEDKEYID0001", "planted+secret/0123456789abcdef"
MISSING = "This environment has no such destination."


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch: Any) -> None:
    monkeypatch.setattr("workflows.activities.ANSWER_SECONDS", 0)


class Server:
    """The server of one environment, with its agent."""

    def __init__(self, env: Environment) -> None:
        self.env, self.host = env, host()
        self.agent: AgentClient = make_agent(host=self.host)[1]
        odoo([env], on=self.host)

    def secrets(self, task: AgentTask) -> Any:
        return self.agent.post(f"/agent/v1/tasks/{task.pk}/job-secrets")


@pytest.fixture
def server(world: Any) -> Server:  # noqa: F811
    return Server(world.envs["A1-prod"])


@pytest.fixture
def admin() -> User:
    return make_admin("boss")


def destination(client: Any, name: str = "Store", **more: Any) -> Destination:
    values = {
        "kind": "s3", "endpoint": "https://s3.example.com", "bucket": "backups", "folder": "odoo",
        "access_key_id": KEY_ID, "region": "eu-central-1",
    } | more  # fmt: skip
    found = Destination.objects.create(name=name, client=client, **values)
    if found.kind == "s3":
        found.set_secret(SECRET, None)
    return found


def ask(user: User, env: Environment, where: Any, key: str = "k", **arguments: Any) -> Operation:
    return services.create_operation(
        user, action_type=KEY, action_version=1, idempotency_key=key,
        arguments=arguments or {"destination": where},
        targets=[{"type": "environment", "id": env.pk}],
    )[0]  # fmt: skip


def effects(operation: Operation) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = operation.plan_revisions.get().content["effects"]
    return found


def given(operation: Operation) -> tuple[dict[str, Any], AgentTask]:
    """The workflow up to the point where the agent has the start."""
    activities.begin_execution(str(operation.pk), 0, 0)
    planned: Any = activities.run_action(str(operation.pk))
    step = planned.get("steps", [planned])[0]
    args = {k: step[k] for k in ("step_id", "task_type", "args", "resource", "host_id")}
    task = steps.ensure_task(operation, **args)
    tell(task, "accepted")
    return args, task


def finish(operation: Operation, step: dict[str, Any], task: AgentTask, end: Any) -> None:
    tell(task, "started")
    tell(task, "succeeded", started())
    assert activities.run_agent_task(str(operation.pk), **step)["outcome"] == "succeeded"
    activities.watch_job(str(operation.pk), step["step_id"], False)
    question = AgentTask.objects.filter(operation=operation, step_id__contains=".ask-").get()
    answer(question, end)
    said = activities.watch_job(str(operation.pk), step["step_id"], False)
    activities.finish(str(operation.pk), said["outcome"], said["reason"])
    operation.refresh_from_db()


def refusal(user: User, env: Environment, where: Any, key: str) -> str:
    with pytest.raises(ValidationError) as refused:
        ask(user, env, where, key)
    return str(refused.value.message_dict)


# who, and which destination ---------------------------------------------------------------------


@pytest.mark.parametrize("role", ["developer", "operations", "functional_consultant"])
def test_no_role_but_administrator_starts_it_by_default(
    server: Server,
    world: Any,  # noqa: F811
    role: str,
) -> None:
    person = make_user("ann")
    grant(person, role, client=world.a)
    ours = destination(world.a)
    with pytest.raises(PermissionDenied, match="does not allow testing a destination"):
        ask(person, server.env, ours.pk)
    assert not Operation.objects.filter(action_type=KEY).exists()
    assert AuditEvent.objects.filter(action="operation.create_denied").exists()


def test_the_permission_decides_it_for_a_person_of_any_role(server: Server, world: Any) -> None:  # noqa: F811
    person = make_user("ann")
    grant(person, "developer", client=world.a)
    PersonCapability.objects.create(user=person, capability="manage_connections", level="all")
    _, task = given(ask(person, server.env, destination(world.a).pk))
    assert server.secrets(task).status_code == 200
    PersonCapability.objects.all().delete()
    assert server.secrets(task).status_code == 404


def test_every_destination_that_is_not_for_it_answers_like_a_missing_one(
    server: Server,
    admin: User,
    world: Any,  # noqa: F811
) -> None:
    others = [
        destination(world.b, "Theirs").pk,
        destination(world.a, "Archived", active=False).pk,
        destination(None, "Shared, not proven").pk,
    ]
    said = {refusal(admin, server.env, pk, f"k{n}") for n, pk in enumerate([*others, 999_999])}
    assert said == {str({"targets": [MISSING]})}


@pytest.mark.parametrize("arguments", [{"destination": "1"}, {"destination": True}, {"x": 1}])
def test_the_request_names_a_destination_and_nothing_else(
    server: Server, admin: User, arguments: dict[str, Any]
) -> None:
    with pytest.raises(ValidationError):
        ask(admin, server.env, None, **arguments)


def test_an_environment_without_a_server_is_refused(admin: User, world: Any) -> None:  # noqa: F811
    env = world.envs["A1-prod"]
    refusal(admin, env, destination(world.a).pk, "k")


# what the job is told ----------------------------------------------------------------------------


def test_the_job_of_this_environment_on_its_server_takes_its_turn(
    server: Server,
    admin: User,
    world: Any,  # noqa: F811
) -> None:
    operation = ask(admin, server.env, destination(world.a).pk)
    (step,) = effects(operation)
    assert step["args"] == {"unit": f"shiso-job-transfer-e{server.env.pk}.service", "kind": "s3"}
    assert step["task_type"] == "core.transfer.test"
    assert step["resource"] == f"{leases.TURN}{server.host.pk}"
    assert step["watch"]["task_type"] == "core.transfer.status"
    assert step["watch"]["longest_seconds"] <= 180


def test_it_waits_while_a_backup_has_its_turn(
    server: Server,
    admin: User,
    world: Any,  # noqa: F811
) -> None:
    other = ask(admin, server.env, destination(world.a).pk, "first")
    given(other)
    second = ask(admin, server.env, Destination.objects.get().pk, "second")
    activities.begin_execution(str(second.pk), 0, 0)
    assert activities.run_action(str(second.pk)) == {"wait": True}


def test_its_job_gets_the_login_and_the_place_and_they_show_nowhere(
    server: Server,
    admin: User,
    world: Any,  # noqa: F811
    caplog: Any,
) -> None:
    caplog.set_level(logging.DEBUG)
    where = destination(world.a, allow_private=True, endpoint="https://S3.Example.com")
    operation = ask(admin, server.env, where.pk)
    step, task = given(operation)
    said = server.secrets(task)
    assert said.status_code == 200, said.content
    values = said.json()["values"]
    assert sorted(values) == ["STORAGE_KEY_ID", "STORAGE_PLACE", "STORAGE_SECRET"]
    assert (values["STORAGE_KEY_ID"], values["STORAGE_SECRET"]) == (KEY_ID, SECRET)
    assert json.loads(values["STORAGE_PLACE"]) == {
        "endpoint": "https://s3.example.com", "region": "eu-central-1", "bucket": "backups",
        "folder": "odoo", "allow_private": True,
    }  # fmt: skip
    finish(operation, step, task, state("done", RUN, until="2027-05-04"))
    shown = api_as(admin).get(f"/api/v1/operations/{operation.pk}").content.decode()
    assert SECRET not in shown and KEY_ID not in shown and "s3.example.com" not in shown
    assert operation.state == Operation.State.SUCCEEDED
    assert SECRET not in caplog.text and KEY_ID not in caplog.text
    stored = everything_stored()
    assert SECRET not in stored
    # the key ID and the address stand on the record itself, and nowhere in what the operation left
    for model in (AuditEvent, AgentTask):
        text = str(list(model.objects.values()))
        assert KEY_ID not in text and "s3.example.com" not in text
    assert KEY_ID not in str(effects(operation)) and "s3.example.com" not in str(effects(operation))
    assert KEY_ID not in str(operation.result)


@pytest.mark.parametrize(
    "change",
    [
        {"endpoint": "https://elsewhere.example.com"},
        {"access_key_id": "ANOTHER"},
        {"allow_private": True},
        {"active": False},
        {"client": "other"},
    ],
)
def test_nothing_is_given_when_the_destination_changed_after_the_start(
    server: Server,
    admin: User,
    world: Any,
    change: dict[str, Any],  # noqa: F811
) -> None:
    where = destination(world.a)
    _, task = given(ask(admin, server.env, where.pk))
    if change.get("client"):
        change = {"client": world.b}
    Destination.objects.filter(pk=where.pk).update(**change)
    assert server.secrets(task).status_code == 404


def test_nothing_is_given_when_the_person_lost_the_permission(
    server: Server,
    admin: User,
    world: Any,  # noqa: F811
) -> None:
    _, task = given(ask(admin, server.env, destination(world.a).pk))
    User.objects.filter(pk=admin.pk).update(is_superuser=False)
    admin.groups.clear()
    admin.grants.all().delete()
    assert server.secrets(task).status_code == 404


def test_a_folder_has_no_secrets(server: Server, admin: User, world: Any) -> None:  # noqa: F811
    where = destination(world.a, kind="local", folder="/srv/backups", endpoint="", bucket="")
    operation = ask(admin, server.env, where.pk)
    (step,) = effects(operation)
    assert step["args"]["kind"] == "local"
    assert step["args"]["folder"] == "/srv/backups"
    _, task = given(operation)
    assert server.secrets(task).status_code == 404
    assert vault.RESERVED  # the names of the vault are not used for a folder
    assert not where.has_secret()


# what the server says ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "end",
    [
        state("failed", RUN, error="storage", code="login_refused"),
        state("failed", RUN, error=SECRET, code=KEY_ID, more=SECRET, until=SECRET),
        state(SECRET, RUN),
        {"state": "done", "invocation_id": RUN, "cursor": "s=1;i=9", "message": SECRET},
    ],
)
def test_of_an_answer_only_fixed_words_are_stored(
    server: Server,
    admin: User,
    world: Any,
    end: dict[str, Any],  # noqa: F811
) -> None:
    operation = ask(admin, server.env, destination(world.a).pk)
    step, task = given(operation)
    finish(operation, step, task, end)
    assert SECRET not in everything_stored()
    assert KEY_ID not in str(operation.result)
    # An answer that cannot be read says nothing about the job: whether it ran is not known.
    known = {"done": Operation.State.SUCCEEDED, "failed": Operation.State.FAILED}
    assert operation.state == known.get(end["state"], Operation.State.NEEDS_ATTENTION)
