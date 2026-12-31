"""A yes given again, a late answer and a message held back never make a server look newer or
older than it is, and the page says what to do."""

from datetime import timedelta
from typing import Any

import pytest

from discovery.models import Resource
from fleet.agents import services as agents
from fleet.agents.models import Agent, AgentTask
from fleet.operations.models import Operation
from fleet.tests.agents_helpers import make_agent
from fleet.tests.test_agent_endpoints import HEARTBEAT
from mail.models import Message
from server_config import extensions, setup
from server_config import services as server_config
from tests.test_environment_setup_screens import allowed, said, state
from tests.test_server_setup import applied, approve, create, end, looked, start, world
from tests.test_server_setup_services import FIRST, choices

pytestmark = pytest.mark.django_db
__all__ = ["allowed", "world"]
THEN, LATER = "2026-12-01T10:00:00Z", "2026-12-31T10:00:00Z"
AGAIN = (
    "Outdated: the server was allowed again since the last check. "
    "Choose Server setup… in the gear menu."
)


def yes(world: Any, since: str, keys: list[str] | None = None) -> None:
    agent = Agent.objects.select_related("host").get(pk=world.agent.pk)
    server = {"approval_keys": keys or [server_config.public_key()], "since": since}
    beat = {**HEARTBEAT, "machine_id": agent.host.machine_id, "server": server}
    agents.record_heartbeat(agent, beat)


def test_the_heartbeat_takes_the_day_of_the_yes() -> None:
    _, client = make_agent()
    server = {"approval_keys": [], "since": THEN}
    assert client.post("/agent/v1/heartbeat", {**HEARTBEAT, "server": server}).status_code == 200
    server["since"] = THEN + "\n"  # `$` lets a line break at the end through
    assert client.post("/agent/v1/heartbeat", {**HEARTBEAT, "server": server}).status_code == 400


def test_a_yes_of_another_day_is_a_new_yes(allowed: Any) -> None:
    yes(allowed, THEN)
    applied(allowed, {"result": "done"})
    yes(allowed, THEN)
    yes(allowed, THEN, ["A" * 43 + "=", server_config.public_key()])
    assert state(allowed) == "Ready: backups"
    yes(allowed, LATER)  # taken back and given again between two heartbeats
    assert state(allowed) == AGAIN


def test_the_first_day_said_is_no_new_yes(allowed: Any) -> None:
    applied(allowed, {"result": "done"})
    yes(allowed, THEN)
    assert state(allowed) == "Ready: backups"


def test_an_answer_that_arrives_late_is_as_old_as_its_question(allowed: Any) -> None:
    operation = create(allowed, setup.APPLY, {"look": str(looked(allowed).pk)})
    approve(allowed, operation)
    started = start(operation)
    said(allowed, [])
    said(allowed, [server_config.public_key()])
    end(operation, *started, {"result": "done"})
    assert state(allowed) == AGAIN


def test_a_set_up_in_the_second_of_the_yes_is_newer_than_it(allowed: Any) -> None:
    operation = create(allowed, setup.APPLY, {"look": str(looked(allowed).pk)})
    approve(allowed, operation)
    started = start(operation)
    second = started[1].issued_at + timedelta(seconds=1)
    AgentTask.objects.update(issued_at=second)  # whole, as always
    Agent.objects.update(server_keys_since=second + timedelta(milliseconds=100))
    Operation.objects.update(started_at=second + timedelta(milliseconds=200))
    end(operation, *started, {"result": "done"})
    assert state(allowed) == "Ready: backups"


def test_ticks_are_not_offered_ticked_after_a_new_yes(allowed: Any) -> None:
    applied(allowed, {"result": "done"})
    looked(allowed, {"result": "nothing", "text": []}, control=True, logs=True)
    one = choices(allowed, "change_server_setup")[FIRST]
    assert (one["control"], one["logs"]) == (True, True)
    assert [r["name"] for r in one["ready"]] == ["acme_prod"]
    said(allowed, [])
    said(allowed, [server_config.public_key()])
    one = choices(allowed, "change_server_setup")[FIRST]
    assert (one["control"], one["logs"]) == (False, False)


def test_a_message_held_back_is_told_with_a_heartbeat_after_the_hour(
    allowed: Any, monkeypatch: Any
) -> None:
    def told() -> list[str]:
        host = allowed.c.host
        found = Message.objects.filter(
            model=host._meta.label_lower,
            record_id=str(host.pk),
            body__endswith=extensions.BY_AGENT,
        )
        return [m.body.removesuffix(f" {extensions.BY_AGENT}") for m in found.order_by("pk")]

    said(allowed, [])  # taken back within the hour of the yes
    before = told()
    assert before == ["Operations allowed on this server."]
    said(allowed, [])
    assert told() == before
    monkeypatch.setattr(extensions, "TOLD_AT_MOST_EVERY", timedelta(0))
    said(allowed, [])
    said(allowed, [])
    assert told() == [*before, "Operations no longer allowed on this server."]


def test_an_environment_without_odoo_says_so_in_the_field(allowed: Any) -> None:
    Resource.objects.filter(kind="runtime").update(state="discovered")
    assert state(allowed) == "This environment has no Odoo to set up."


def test_the_plan_names_the_ticks_as_the_window_does(allowed: Any) -> None:
    worded = setup.ACTIONS[setup.APPLY].rows
    assert worded
    order = {"action": "allow", "unit": FIRST, "control": True, "logs": False}
    (row,) = worded(
        [{"order": order, "about": {"part": "service", "databases": []}}], allowed.admin
    )
    assert row["what"] == "Change what SHISO may do"
