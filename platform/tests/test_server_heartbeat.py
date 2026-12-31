"""What an agent says about its server's yes, for people to read, and the number of others that a
look reports. Nothing is decided from either."""

import json
from typing import Any

import pytest

from base.audit.models import AuditEvent
from base.tests.invitations_grants_helpers import api_as
from fleet.agents import job_secrets
from fleet.agents.models import Agent
from fleet.tests.agents_helpers import make_agent, make_task
from fleet.tests.test_agent_endpoints import HEARTBEAT
from mail.models import Message
from server_config import services as server_config
from server_config import setup
from tests.deploy_check_helpers import World
from tests.test_server_setup import LINES, looked, read, running_apply, world

pytestmark = pytest.mark.django_db
__all__ = ["world"]
OLD_KEY = "A" * 43 + "="
OTHER_KEY = "B" * 43 + "="
EVENTS = ("server_allowed", "server_not_allowed", "server_key_changed")


def beat(client: Any, keys: list[str] | None, **changes: Any) -> Any:
    said = {} if keys is None else {"server": {"approval_keys": keys}}
    return client.post("/agent/v1/heartbeat", {**HEARTBEAT, **said, **changes})


def stored(agent: Agent) -> Any:
    return Agent.objects.get(pk=agent.pk).server_keys


def recorded() -> list[str]:
    actions = [f"server_config.{name}" for name in EVENTS]
    found = AuditEvent.objects.filter(action__in=actions).order_by("pk")
    return [e.action.removeprefix("server_config.") for e in found]


def test_an_older_agent_says_nothing_and_is_told_that_it_may() -> None:
    agent, client = make_agent()
    reply = beat(client, None)
    assert reply.status_code == 200 and reply.json()["takes_server"] is True
    assert stored(agent) is None and recorded() == []


def test_what_was_said_stays_until_something_else_is_said() -> None:
    agent, client = make_agent()
    assert beat(client, [OLD_KEY]).status_code == 200
    assert beat(client, None).status_code == 200  # the first beat of a restarted agent
    assert stored(agent) == [OLD_KEY]


def test_each_change_is_recorded_once() -> None:
    agent, client = make_agent()
    said = [[], [], [OLD_KEY], [OLD_KEY], [OTHER_KEY, OLD_KEY], [OLD_KEY, OTHER_KEY], [], []]
    for keys in said:
        assert beat(client, keys).status_code == 200
    assert recorded() == ["server_allowed", "server_key_changed", "server_not_allowed"]
    lines = Message.objects.filter(model="agents.host", record_id=str(agent.host_id))
    ours = [m.body for m in lines if "Reported by the agent" in m.body]
    assert len(ours) == 1, [m.body for m in lines]  # one an hour; the audit has all three


def test_another_machine_says_nothing_about_the_yes() -> None:
    agent, client = make_agent()
    assert beat(client, [OLD_KEY], machine_id="f" * 32).status_code == 403
    assert stored(agent) is None and recorded() == []


@pytest.mark.parametrize(
    "server",
    [
        {},
        {"approval_keys": ["short"]},
        {"approval_keys": [OLD_KEY, OLD_KEY]},
        {"approval_keys": [OLD_KEY, OTHER_KEY, "C" * 43 + "="]},
        {"approval_keys": [], "backup_folder": "/var/backups/shiso"},
    ],
)
def test_nothing_else_fits_in_what_is_said(server: Any) -> None:
    _, client = make_agent()
    reply = client.post("/agent/v1/heartbeat", {**HEARTBEAT, "server": server})
    assert reply.status_code == 400


def test_the_server_says_whether_the_yes_is_for_this_key(world: World) -> None:
    def shown() -> str:
        host = api_as(world.admin).get(f"/api/v1/models/agents.host/{world.c.host.pk}")
        return str(host.json()["agent"]["permissions"])

    def says(keys: list[str] | None) -> str:
        Agent.objects.filter(pk=world.agent.pk).update(server_keys=keys)
        return shown()

    key = server_config.public_key()
    assert says(None) == ""
    assert says([]) == "monitoring"
    assert says([key]) == "allowed"
    assert says([OLD_KEY, key]) == "allowed"
    assert says([OLD_KEY]) == "key_outdated"


@pytest.mark.parametrize("keys", [[], [OLD_KEY]])
def test_no_order_rests_on_what_the_agent_says(world: World, keys: list[str]) -> None:
    """The server itself refuses: SHISO signs what was approved whatever was said last."""
    Agent.objects.filter(pk=world.agent.pk).update(server_keys=keys)
    _, task = running_apply(world)
    assert job_secrets.give(task.agent, str(task.pk))["signature"]


@pytest.mark.parametrize("where", [{"reason": "a\x00b"}, {"a\x00b": 1}, {"text": [["\x00"]]}])
def test_a_result_with_a_nul_character_is_refused(where: Any) -> None:
    agent, client = make_agent()
    task = make_task(agent)
    body = {
        "task_id": str(task.pk), "state": "succeeded", "output": where,
        "error_code": None, "journal_seq": 1,
    }  # fmt: skip
    reply = client.post(f"/agent/v1/tasks/{task.pk}/result", json.loads(json.dumps(body)))
    assert reply.status_code == 400
    assert reply.json()["error"]["code"] == "schema_invalid"


def test_the_number_of_others_is_kept_without_any_name(world: World) -> None:
    operation = looked(world, {"result": "ready", "text": LINES, "others": 2})
    assert read(operation, world.admin).json()["others"] == 2
    assert (operation.result or {})["output"] == {"result": "answered", "others": 2}


def test_a_look_that_counted_nothing_has_no_number(world: World) -> None:
    operation = looked(world, {"result": "ready", "text": LINES})
    assert read(operation, world.admin).json()["others"] is None
    assert (operation.result or {})["output"] == {"result": "answered"}


@pytest.mark.parametrize("others", [-1, True, "2", None, 100_000])
def test_a_number_that_is_none_is_not_shown(world: World, others: Any) -> None:
    operation = looked(world, {"result": "ready", "text": LINES, "others": others})
    assert read(operation, world.admin).json()["message"] == setup.UNSHOWN
    assert (operation.result or {})["output"] == {"result": "answered"}


def test_a_refused_look_keeps_no_number(world: World) -> None:
    """People of a project read what an operation keeps, and a refusal shows them nothing."""
    operation = looked(world, {"result": "refused", "reason": "it runs as root", "others": 5})
    assert "others" not in str(operation.result)
