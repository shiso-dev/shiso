"""Which secrets a job of this module gets: those of its operation's environment only. Two clients
back up at the same moment, each on its own server or both on one, where one agent starts both jobs.

The backup of a database runs as Odoo's user and gets none, so a made-up answer stands in. When the
action gets a function of its own, `sides` takes that one and these tests fail until they plant what
it reads and ask for the step it answers."""

from dataclasses import replace
from typing import Any

import pytest

from backup.actions import ACTION
from base.tests.agents_helpers import AgentClient, error_of
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import make_admin
from base.vault import services as vault
from fleet.agents.models import AgentTask
from fleet.operations.actions import ACTIONS
from fleet.operations.models import Operation
from fleet.tests.agents_helpers import make_agent
from workflows import activities
from workflows.tests.long_job_helpers import started, tell
from workflows.tests.service_control_helpers import host
from workflows.tests.service_control_helpers import one_connection as one_connection

from .backup_helpers import KEY, begin, looks, odoo, take

pytestmark = pytest.mark.django_db


def value(env: Any) -> str:
    return f"planted-for-{env.pk}-only"


def of_the_environment(operation: Operation, task: AgentTask) -> dict[str, str]:
    return {"password": vault.get(f"test.backup.{operation.targets[0]['id']}")}


class Side:
    """A client whose backup starts now: the agent has the task and asks for the job's secrets."""

    def __init__(self, env: Any, unit: str, server: tuple[Any, AgentClient]) -> None:
        self.env, (where, self.agent) = env, server
        vault.store(None, f"test.backup.{env.pk}", value(env))
        odoo([env], unit, on=where)
        self.operation = take(make_admin(f"admin-{env.pk}"), env)
        looks(self.operation, begin(self.operation)[0])
        self.task = AgentTask.objects.get(operation=self.operation, type="core.backup.start")
        tell(self.task, "accepted")

    def ask(self, task: AgentTask) -> Any:
        return self.agent.post(f"/agent/v1/tasks/{task.pk}/job-secrets")


@pytest.fixture(params=["one server", "two servers"])
def sides(request: Any, world: Any, monkeypatch: Any) -> tuple[Side, Side]:
    monkeypatch.setattr("workflows.activities.ANSWER_SECONDS", 0)
    action = ACTIONS[KEY]
    # No turn on the server (`job_memory`): these two backups run at the same moment.
    monkeypatch.setitem(
        ACTIONS,
        KEY,
        replace(action, secrets=action.secrets or of_the_environment, job_memory=None),
    )

    def server() -> tuple[Any, AgentClient]:
        where = host()
        return where, make_agent(host=where)[1]

    first = server()
    second = first if request.param == "one server" else server()
    return (
        Side(world.envs["A1-prod"], "odoo-a.service", first),
        Side(world.envs["B1-prod"], "odoo-b.service", second),
    )


def test_a_job_gets_the_secrets_of_its_own_client_only(sides: tuple[Side, Side]):
    assert sides[0].env.client_id != sides[1].env.client_id
    for side in sides:
        said = side.ask(side.task)
        assert said.status_code == 200, said.content
        assert said.json()["values"] == {"password": value(side.env)}


def test_the_agent_of_another_clients_server_gets_nothing(sides: tuple[Side, Side]):
    a, b = sides
    if a.agent is b.agent:
        pytest.skip("one agent starts both jobs")
    for asks, other in ((a, b), (b, a)):
        said = asks.ask(other.task)
        error_of(said, 404, "task_not_found")
        assert value(other.env) not in said.content.decode()


def test_the_job_that_runs_as_odoos_user_gets_none(sides: tuple[Side, Side], monkeypatch: Any):
    monkeypatch.setitem(ACTIONS, KEY, ACTION)  # the action as the module ships it
    for side in sides:
        error_of(side.ask(side.task), 404, "task_not_found")


def test_a_question_about_the_running_job_gets_nothing(sides: tuple[Side, Side]):
    side = sides[0]
    tell(side.task, "started")
    tell(side.task, "succeeded", started())
    activities.watch_job(str(side.operation.pk), side.task.step_id, False)
    question = AgentTask.objects.get(operation=side.operation, type="core.backup.status")
    tell(question, "accepted")
    error_of(side.ask(question), 404, "task_not_found")
