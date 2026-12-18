"""A7 against a real agent: a platform that accepts protocol 1-2 but gives mutations only at 2,
and the built Go agent, which speaks only 1. The agent must still enrol, heartbeat and run an
observation, and must never be offered the mutation queued for it.

It commits data; the roles a flush removes are put back by conftest.py.
"""

import time
from datetime import timedelta
from typing import Any

import pytest

from base.tests.a5_harness import Platform, wait_until
from base.tests.outbox_helpers import admin_and_client, committed
from fleet.agents.models import Agent as AgentRow
from fleet.agents.models import AgentTask
from fleet.agents.tasks import issue_task
from fleet.operations import leases
from fleet.tests.a5_harness import Agent, make_agent
from fleet.tests.agents_helpers import make_operation

pytestmark = pytest.mark.integration
admin_and_client = admin_and_client  # fixtures, imported for pytest to find
make_agent = make_agent


@pytest.fixture
def platform():
    server = Platform(SHISO_AGENT_PROTOCOL_ACCEPTED="1-2", SHISO_AGENT_PROTOCOL_MUTATION="2-2")
    server.start()
    yield server
    server.stop()


def queue(agent: Agent, task_type: str, args: dict[str, Any], generation: int) -> AgentTask:
    """A task made in this process, whose settings (1-1 and 1-1) still allow it, as if the
    platform's range had been narrowed after it was queued."""
    operation = make_operation()
    resource = "host:1"
    if generation:
        generation = leases.acquire(operation, [resource], timedelta(minutes=20))[resource]
    return issue_task(
        agent=AgentRow.objects.get(pk=agent.agent_id), operation=operation, step_id="step-1",
        type=task_type, type_version=1, args=args, resource=resource,
        fencing_generation=generation, authority_ref="approval:1", ttl=timedelta(minutes=15),
    )  # fmt: skip


@committed
def test_an_agent_outside_the_mutation_range_observes_but_is_never_given_a_mutation(make_agent):
    agent = make_agent()
    mutation = queue(agent, "noop.marker", {"name": "must-not-run"}, generation=1)
    facts = queue(agent, "host.facts", {}, generation=0)
    row = AgentRow.objects.get(pk=agent.agent_id)
    agent.start()

    wait_until(lambda: AgentTask.objects.get(pk=facts.pk).state == "succeeded", "host.facts", 90)
    output = facts.results.get(state="succeeded").output or {}
    assert output["agent_version"] and output["os"]["family"]  # a real observation came back
    assert AgentRow.objects.get(pk=row.pk).last_seen is not None

    time.sleep(15)  # several polls of 3 to 5 seconds
    mutation.refresh_from_db()
    assert (mutation.state, mutation.last_offered_at) == ("pending", None)
    assert agent.marker("must-not-run") is None and agent.runs("must-not-run") == []
    assert "task received" not in agent.log() and "must-not-run" not in agent.log()
