"""A5, the whole chain: operation -> approval -> outbox -> Temporal workflow -> `run_agent_task`
activity -> database -> real agent -> host -> results -> verdict.

Real processes throughout (runserver, the Temporal worker, the built Go agent, the dev Temporal
server). `SHISO_RECORD_HISTORIES=1 pytest -k agent_operation_runs_once` records the replay fixture
of the agent branch of the workflow.
"""

from datetime import timedelta

import pytest
from django.utils import timezone

from base.audit.models import AuditEvent
from base.tests.a5_harness import make_worker, platform, wait_until
from base.tests.outbox_helpers import admin_and_client as admin_and_client
from base.tests.outbox_helpers import committed
from base.tests.outbox_helpers import workflow_ids as workflow_ids
from base.tests.workflow_helpers import activities_run, outcome, phase, record_history
from fleet.agents.models import AgentTask
from fleet.operations import leases
from fleet.operations.models import ResourceFence, ResourceLease

from .a5_harness import make_agent
from .a5_workflow_helpers import start_agent_operation, the_task

pytestmark = pytest.mark.integration
make_agent, make_worker, platform = make_agent, make_worker, platform

WAIT = 120.0


@committed
def test_agent_operation_runs_once_on_the_host_and_succeeds(
    admin_and_client, workflow_ids, make_agent, make_worker
):
    admin, client = admin_and_client
    agent = make_agent()
    agent.start()
    make_worker()
    operation, workflow_id = start_agent_operation(admin, client, agent, workflow_ids)

    assert outcome(workflow_id) == "succeeded"
    operation.refresh_from_db()
    task = the_task(operation)
    assert operation.state == "succeeded"
    assert operation.result == {
        "task_id": str(task.pk),
        "type": "noop.marker",
        "output": {"marker": "m1", "sleep_ms": 0},
    }
    assert (task.status, task.step_id, task.fencing_generation) == ("succeeded", "step-1", 1)
    assert set(task.results.values_list("fence", flat=True)) == {"current"}
    assert task.resource == f"host:{agent.host.pk}" and task.agent_id == agent.agent_id
    assert agent.marker("m1") == str(task.pk) and len(agent.runs("m1")) == 1
    # the lease was released only after the current, terminal result was in
    lease = ResourceLease.objects.get(resource=task.resource)
    assert lease.released_at is not None and lease.generation == 1
    assert not ResourceFence.objects.get(resource=task.resource).needs_reconciliation
    assert activities_run(workflow_id) == [
        "load_authority", "begin_execution", "run_action", "run_agent_task", "finish",
    ]  # fmt: skip
    record_history(workflow_id, "agent_noop_marker")


@committed
def test_kill_minus_nine_mid_effect_is_reported_interrupted_not_rerun_and_needs_attention(
    admin_and_client, workflow_ids, make_agent, make_worker
):
    admin, client = admin_and_client
    agent = make_agent()
    agent.start()
    make_worker()
    operation, workflow_id = start_agent_operation(
        admin, client, agent, workflow_ids, sleep_ms=100_000
    )
    wait_until(
        lambda: AgentTask.objects.filter(operation=operation, results__state="started").exists(),
        "the effect to start on the host",
        WAIT,
    )
    task = the_task(operation)
    assert len(agent.runs("m1")) == 1  # the effect began...
    agent.kill9()  # ...and the process dies in the middle of it, with no chance to say anything
    assert agent.marker("m1") is None
    task.refresh_from_db()
    assert (task.state, task.needs_attention) == ("started", False)  # the platform knows no more
    operation.refresh_from_db()
    assert operation.state == "running" and phase(workflow_id) == "waiting_for_agent"

    agent.start()  # restart: the journal says started, so the agent must not run it again
    assert outcome(workflow_id) == "needs_attention"

    task.refresh_from_db()
    operation.refresh_from_db()
    results = list(task.results.order_by("journal_seq"))
    assert [(r.state, r.error_code) for r in results] == [
        ("accepted", ""), ("started", ""), ("failed", "interrupted"),
    ]  # fmt: skip
    assert (task.state, task.status, task.attention_reason) == (
        "failed", "needs_attention", "interrupted",
    )  # fmt: skip
    assert operation.state == "needs_attention" and operation.result is None
    assert len(agent.runs("m1")) == 1 and agent.marker("m1") is None  # not re-run, blindly or not
    # the lease is kept: it will expire and flag the resource instead of pretending all is well
    assert ResourceLease.objects.get(resource=task.resource).released_at is None
    assert AuditEvent.objects.filter(action="operation.needs_attention").count() == 1
    assert AuditEvent.objects.filter(
        action="agent_task.needs_attention", target_id=str(task.pk)
    ).exists()
    # still nothing a few polls later: nothing re-runs the effect
    agent.stop()
    assert len(agent.runs("m1")) == 1


@committed
def test_a_step_whose_lease_was_taken_away_is_needs_attention_never_success(
    admin_and_client, workflow_ids, make_agent, make_worker
):
    """Another holder (here: expiry plus the sweep) makes the old holder's result stale."""
    admin, client = admin_and_client
    agent = make_agent()
    agent.start()
    make_worker()
    operation, workflow_id = start_agent_operation(
        admin, client, agent, workflow_ids, sleep_ms=6000
    )
    wait_until(
        lambda: AgentTask.objects.filter(operation=operation, results__state="started").exists(),
        "the effect to start on the host",
        WAIT,
    )
    task = the_task(operation)
    ResourceLease.objects.filter(resource=task.resource, released_at=None).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    assert leases.expire_leases() == 1  # what the scheduled sweep does (test_a5_lease_sweep.py)

    assert outcome(workflow_id) == "needs_attention"
    task.refresh_from_db()
    operation.refresh_from_db()
    assert agent.marker("m1") == str(task.pk)  # the effect happened on the host; nobody hides it
    last = task.results.get(state="succeeded")
    assert (last.fence, last.output) == ("stale", {"marker": "m1", "sleep_ms": 6000})  # as sent
    assert (task.state, task.status, task.attention_reason) == (
        "succeeded", "needs_attention", "stale_fence",
    )  # fmt: skip
    assert operation.state == "needs_attention" and operation.result is None
    assert ResourceFence.objects.get(resource=task.resource).needs_reconciliation
