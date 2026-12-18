"""A5 against a real agent: the built Go binary, enrolled over HTTP with a real token, polling a
real `runserver` on the test database. No Temporal here (see test_a5_workflow.py); tasks are
issued the way the workflow activity issues them: under a lease, with its generation.

Judged by the database, the agent's marker files and its log. The host is a temporary directory.
"""

import time
from datetime import timedelta
from typing import Any

import pytest

from base.tests.a5_harness import platform, wait_until
from base.tests.outbox_helpers import admin_and_client, committed
from fleet.agents.models import Agent as AgentRow
from fleet.agents.models import AgentTask
from fleet.agents.tasks import issue_task
from fleet.operations import leases
from fleet.tests.a5_harness import Agent, make_agent
from fleet.tests.agents_helpers import make_operation

pytestmark = pytest.mark.integration
admin_and_client = admin_and_client  # fixtures, imported for pytest to find
make_agent, platform = make_agent, platform

AGENT_WAIT = 90.0  # the agent polls every 3 to 5 s; a heartbeat every 30 s


def lease_task(
    agent: Agent,
    *,
    name: str = "m1",
    sleep_ms: int | None = None,
    resource: str = "host:1",
    generation: int | None = None,
    ttl: timedelta = timedelta(minutes=15),
) -> AgentTask:
    """A noop.marker task as the workflow activity makes it: its own operation, its own lease."""
    operation = make_operation()
    if generation is None:
        generation = leases.acquire(operation, [resource], timedelta(minutes=20))[resource]
    args: dict[str, Any] = {"name": name}
    if sleep_ms is not None:
        args["sleep_ms"] = sleep_ms
    return issue_task(
        agent=AgentRow.objects.get(pk=agent.agent_id), operation=operation, step_id="step-1",
        type="noop.marker", type_version=1, args=args, resource=resource,
        fencing_generation=generation, authority_ref="approval:1", ttl=ttl,
    )  # fmt: skip


def states(task: AgentTask) -> list[str]:
    results = task.results.order_by("journal_seq")
    return [r.state + (f"/{r.error_code}" if r.error_code else "") for r in results]


def reload(task: AgentTask) -> AgentTask:
    task.refresh_from_db()
    return task


@committed
def test_a_task_runs_on_the_real_agent_and_every_state_is_recorded(make_agent):
    agent = make_agent()
    agent.start()
    task = lease_task(agent, generation=None)
    wait_until(lambda: reload(task).state == "succeeded", "the task to succeed", AGENT_WAIT)

    assert states(task) == ["accepted", "started", "succeeded"]
    results = list(task.results.order_by("journal_seq"))
    assert [r.journal_seq for r in results] == sorted({r.journal_seq for r in results})
    assert {r.fence for r in results} == {"current"}
    assert results[-1].output == {"marker": "m1", "sleep_ms": 0}
    assert (task.status, task.needs_attention) == ("succeeded", False)
    assert agent.marker("m1") == str(task.pk)
    assert len(agent.runs("m1")) == 1


@committed
def test_a_replayed_task_has_no_second_effect(make_agent):
    agent = make_agent()
    agent.start()
    task = lease_task(agent)
    wait_until(lambda: reload(task).state == "succeeded", "the first run", AGENT_WAIT)
    assert len(agent.runs("m1")) == 1

    # The platform offers the same task again, as it does when it never heard the result.
    AgentTask.objects.filter(pk=task.pk).update(state="pending", last_offered_at=None)
    wait_until(
        lambda: "already journalled" in agent.log(), "the agent to meet the task again", AGENT_WAIT
    )
    assert len(agent.runs("m1")) == 1  # the journal remembered; the effect did not run again
    assert agent.marker("m1") == str(task.pk)


@committed
def test_a_task_for_another_agent_is_never_delivered_to_this_one(make_agent):
    mine, theirs = make_agent("mine"), make_agent("theirs")
    mine.start()  # the other agent is enrolled but not running
    foreign = lease_task(theirs, name="foreign", resource="host:2")
    control = lease_task(mine, name="control", resource="host:3")
    wait_until(lambda: reload(control).state == "succeeded", "the control task", AGENT_WAIT)
    time.sleep(10)  # a few more polls of the running agent: it asks for work every 3 to 5 seconds
    reload(foreign)
    assert (foreign.state, foreign.last_offered_at) == ("pending", None)
    assert mine.marker("foreign") is None and not mine.runs("foreign")
    assert foreign.agent_id == theirs.agent_id != mine.agent_id


@committed
@pytest.mark.parametrize(
    "damage, status",
    [
        pytest.param({"step_id": "bad step!"}, "rejected", id="invalid step_id"),
        pytest.param({"args": {"name": "m1", "ratio": 1.5}}, "rejected", id="float in args"),
        # no lease can match a garbled resource, so the platform also finds the fence stale
        pytest.param({"resource": "Host/1"}, "needs_attention", id="invalid resource"),
    ],
)
def test_a_malformed_envelope_is_rejected_with_the_schema_code(make_agent, damage, status):
    agent = make_agent()
    task = lease_task(agent)
    AgentTask.objects.filter(pk=task.pk).update(**damage)  # break it after issue_task validated it
    agent.start()  # only now: it must not meet the task before it is damaged
    wait_until(lambda: reload(task).state == "rejected", "the rejection", AGENT_WAIT)
    assert states(task) == ["rejected/schema_invalid"]
    assert agent.marker("m1") is None and not agent.runs("m1")
    assert task.status == status


@committed
def test_platform_down_the_agent_keeps_working_and_reports_when_it_returns(make_agent, platform):
    agent = make_agent()
    agent.start()
    task = lease_task(agent, sleep_ms=4000)
    wait_until(lambda: task.results.filter(state="accepted").exists(), "accepted", AGENT_WAIT)

    platform.stop()  # the web process is gone while the effect runs
    wait_until(lambda: agent.marker("m1"), "the effect to finish with no platform", 30)
    assert reload(task).state != "succeeded"  # nothing could be told
    wait_until(lambda: "results not delivered" in agent.log(), "the agent to notice", 30)

    platform.start()
    wait_until(lambda: reload(task).state == "succeeded", "the backlog to be reported", AGENT_WAIT)
    assert states(task) == ["accepted", "started", "succeeded"]
    seqs = list(task.results.order_by("journal_seq").values_list("journal_seq", flat=True))
    assert seqs == sorted(seqs) and len(set(seqs)) == 3
    assert len(agent.runs("m1")) == 1 and agent.marker("m1") == str(task.pk)
