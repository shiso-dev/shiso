"""The agent, end to end (`pytest -m agent_gate`; runs in the CI test job).

End to end with real processes: the platform (`runserver`), a Temporal worker, the dispatcher
(`run_dispatcher --once`), and the built Go agent enrolled over HTTP; the dev Temporal server.
Operations are created and approved through `/api/v1/` by the M02 world's administrators (real
sessions, MFA, a second approver), run by the workflow, and judged by the API, the database, the
agent's journal and files, and its log. Each exit item has a positive control: the same flow
succeeds when nothing is wrong, so a broken setup cannot pass as a refusal. Most protections have
their own unit and A5/A7 tests; this suite asserts them end to end in one place. Items that need
systemd (install, revoke with the unit, wrong host with the unit, outage with a running Odoo unit,
failed upgrade) are in scripts/acceptance/m04_gate.sh.
"""

import json
import shutil
import subprocess
import time
import uuid
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from django.utils import timezone

from base.tests.a5_harness import agent_binary, make_worker, platform, wait_until
from base.tests.m02_world import World, ok
from base.tests.outbox_helpers import committed, dispatch_once
from base.tests.workflow_helpers import outcome, wait_phase
from discovery.tests.m02_world import world
from fleet.agents import services
from fleet.agents.models import AgentTask, EnrollmentToken
from fleet.operations import leases
from fleet.operations.models import Operation, ResourceFence, ResourceLease
from fleet.tests.a5_harness import Agent
from fleet.tests.m02_world import reap

from .test_a5_agent_e2e import lease_task, reload, states
from .test_m02_gate import approve, detail, workflow_of

pytestmark = [pytest.mark.agent_gate, pytest.mark.integration]
world, reap = world, reap
make_worker, platform = make_worker, platform  # fixtures

WAIT = 120.0  # the agent polls every 3 to 5 s and heartbeats every 30 s


@pytest.fixture
def agents(tmp_path: Path, platform: Any, world: World) -> Iterator[Callable[[str], Agent]]:
    made: list[Agent] = []

    def make(name: str = "a") -> Agent:
        agent = Agent(tmp_path / name, platform, world.admin, name)
        made.append(agent)
        return agent

    yield make
    for agent in made:
        agent.stop()


def create_operation(w: World, agent: Agent, name: str = "m1", **arguments: Any) -> Any:
    return w.admin_api.post(
        "/api/v1/models/operations.operation/",
        {
            "action_type": "agent.noop_marker",
            "action_version": 1,
            "targets": [{"type": "host", "id": agent.host.pk}],
            "arguments": {"name": name, **arguments},
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex,
    )


def run_operation(w: World, agent: Agent, name: str = "m1", **arguments: Any) -> tuple[str, str]:
    """Through the API: create, a real approval by the second administrator, the dispatcher
    starts the workflow and delivers the approval signal."""
    operation_id = str(ok(create_operation(w, agent, name, **arguments), 202)["id"])
    ok(approve(w.approver_api, operation_id))
    workflow_id = workflow_of(operation_id)
    assert dispatch_once().returncode == 0
    return operation_id, workflow_id


def the_task(operation_id: str) -> AgentTask:
    return AgentTask.objects.get(operation_id=operation_id)


def started(operation_id: str) -> AgentTask:
    wait_until(
        lambda: AgentTask.objects.filter(
            operation_id=operation_id, results__state="started"
        ).exists(),
        "the effect to start on the host",
        WAIT,
    )
    return the_task(operation_id)


def journal(agent: Agent) -> str:
    """The agent's journal, read-only from a copy (the agent holds the file open)."""
    copy = agent.state.parent / "journal.copy"
    shutil.copyfile(agent.state / "journal.db", copy)
    done = subprocess.run(
        [str(agent_binary()), "journal-dump", str(copy)], capture_output=True, text=True, check=True
    )
    return done.stdout


# --- 0. the positive control for everything below ------------------------------------------------


@committed
def test_control_an_approved_operation_runs_once_on_the_real_agent(
    world, reap, agents, make_worker
):
    w = world
    agent = agents()
    agent.start()
    make_worker()
    operation_id, workflow_id = run_operation(w, agent)
    assert outcome(workflow_id) == "succeeded"
    task = the_task(operation_id)
    assert detail(w, operation_id)["state"] == "succeeded"
    assert (task.status, states(task)) == ("succeeded", ["accepted", "started", "succeeded"])
    assert set(task.results.values_list("fence", flat=True)) == {"current"}
    assert agent.marker("m1") == str(task.pk) and len(agent.runs("m1")) == 1
    assert "succeeded#" in journal(agent) and str(task.pk) in journal(agent)


# --- 1. revoked and expired identities ---------------------------------------------------------


@committed
def test_a06_revoke_during_a_live_connection_denies_new_work_and_stops_safely(
    world, reap, agents, make_worker
):
    """The declared safe stop (agent-v1.md section 9.2): the next request is 401 agent_revoked; the
    agent takes no more work and polls no more; an effect that is running is given the 30 s
    shutdown grace (this one finishes and is journalled, its result is never accepted); the process
    exits 3 and the unit does not restart it; the journal is kept."""
    w = world
    agent = agents()
    agent.start()
    make_worker()
    operation_id, _ = run_operation(w, agent, sleep_ms=8000)
    task = started(operation_id)  # control: the agent was connected and working
    ok(
        w.admin_api.post(
            f"/api/v1/models/agents.host/{agent.host.pk}/actions/revoke", {}, format="json"
        )
    )

    assert agent.proc is not None and agent.proc.wait(timeout=90) == 3
    log = agent.log()
    assert "agent_revoked" in log and "Stopping; no further requests" in log
    assert agent.marker("m1") == str(task.pk)  # the effect finished inside the grace
    assert len(agent.runs("m1")) == 1
    dumped = journal(agent)
    assert f"{task.pk} noop.marker" in dumped and "succeeded#" in dumped  # journalled
    task.refresh_from_db()
    assert task.state == "started"  # the revoked agent's later results were never accepted
    assert detail(w, operation_id)["state"] != "succeeded"

    # New work is denied: an approved operation for the revoked host fails; nothing reaches it.
    operation2, workflow2 = run_operation(w, agent, name="m2")
    assert outcome(workflow2) in {"failed", "needs_attention"}
    assert not AgentTask.objects.filter(operation_id=operation2).exists()
    assert agent.runs("m2") == []
    # Starting the same agent again changes nothing: it is refused at its first request, exit 3.
    agent.start()
    assert agent.proc is not None and agent.proc.wait(timeout=60) == 3
    assert agent.runs("m2") == [] and f"{task.pk} noop.marker" in journal(agent)


@committed
def test_a06_revoke_with_a_long_effect_abandons_it_after_the_grace(
    world, reap, agents, make_worker
):
    w = world
    agent = agents()
    with agent.config.open("a") as toml:  # a short grace: the 100 s effect cannot finish inside it
        toml.write('shutdown_grace_seconds = "10"\n')
    agent.start()
    make_worker()
    operation_id, _ = run_operation(w, agent, sleep_ms=100_000)
    task = started(operation_id)
    ok(
        w.admin_api.post(
            f"/api/v1/models/agents.host/{agent.host.pk}/actions/revoke", {}, format="json"
        )
    )

    # the 10 s grace ends it, not the 100 s effect
    assert agent.proc is not None and agent.proc.wait(timeout=60) == 3
    assert agent.marker("m1") is None and len(agent.runs("m1")) == 1
    assert not list((agent.state / "markers").glob("*.tmp-*"))  # nothing half written
    before = journal(agent)
    assert (
        f"{task.pk} noop.marker" in before and "started#" in before and "succeeded#" not in before
    )
    agent.start()  # the next start settles it, and still exits 3
    assert agent.proc is not None and agent.proc.wait(timeout=60) == 3
    after = journal(agent)
    assert "failed#" in after and f"{task.pk} noop.marker" in after  # interrupted, journal kept
    assert len(agent.runs("m1")) == 1  # never run again


@committed
def test_an_expired_or_used_enrolment_token_is_refused_and_a_fresh_one_enrols(
    world, reap, platform, tmp_path
):
    w = world

    def enrol(name: str, token: str) -> subprocess.CompletedProcess[str]:
        state = tmp_path / name / "state"
        config = tmp_path / name / "agent.toml"
        config.parent.mkdir(parents=True)
        config.write_text(f'platform_url = "{platform.url}"\nstate_dir = "{state}"\n')
        return subprocess.run(
            [str(agent_binary()), "enroll", "--config", str(config), "--token-stdin"],
            input=token + "\n", capture_output=True, text=True, timeout=60,
        )  # fmt: skip

    fresh_host = services.create_host(w.admin, f"fresh-{w.tag}")
    _, token = services.issue_enrollment_token(w.admin, fresh_host)
    assert enrol("fresh", token).returncode == 0  # control
    assert enrol("again", token).returncode != 0  # single use

    old_host = services.create_host(w.admin, f"old-{w.tag}")
    row, expired = services.issue_enrollment_token(w.admin, old_host)
    EnrollmentToken.objects.filter(pk=row.pk).update(
        expires_at=timezone.now() - timedelta(minutes=1)
    )
    refused = enrol("expired", expired)
    assert (
        refused.returncode != 0 and not (tmp_path / "expired" / "state" / "enrolment.json").exists()
    )


# --- 2. malformed parameters ---------------------------------------------------------------------


@committed
def test_malformed_parameters_are_rejected_by_the_api_and_by_the_agent(
    world, reap, agents, make_worker
):
    w = world
    agent = agents()
    bad_arguments: list[dict[str, Any]] = [
        {"name": "Bad Name!"},
        {"name": "m1", "sleep_ms": 10**9},
        {"name": "m1", "sleep_ms": "soon"},
        {"name": "m1", "extra": 1},
    ]
    for bad in bad_arguments:
        name = bad.pop("name", "m1")
        response = create_operation(w, agent, name, **bad)
        assert response.status_code == 400, (bad, response.content[:200])
    assert not Operation.objects.filter(action_type="agent.noop_marker").exists()
    assert create_operation(w, agent).status_code == 202  # control: the same call, valid

    # Past the API: an envelope damaged after the platform validated it is rejected on the host.
    control = lease_task(agent, name="control", resource="host:41")
    float_args = lease_task(agent, name="floaty", resource="host:42")
    tampered = lease_task(agent, name="tamper", resource="host:43")
    AgentTask.objects.filter(pk=float_args.pk).update(args={"name": "floaty", "ratio": 1.5})
    AgentTask.objects.filter(pk=tampered.pk).update(
        args={"name": "different"}
    )  # hash no longer fits
    agent.start()  # only now: it would take a task that is still whole
    wait_until(lambda: reload(control).state == "succeeded", "the control task", WAIT)
    wait_until(lambda: reload(float_args).state == "rejected", "the float to be rejected", WAIT)
    wait_until(lambda: reload(tampered).state == "rejected", "the tampered task", WAIT)
    assert states(float_args) == ["rejected/schema_invalid"]
    assert states(tampered) == ["rejected/args_hash_mismatch"]
    assert agent.marker("floaty") is None and agent.marker("tamper") is None
    assert agent.marker("different") is None and agent.marker("control") == str(control.pk)


# --- 3. wrong-host requests ------------------------------------------------------------------


@committed
def test_wrong_host_a_foreign_task_is_never_delivered_and_a_moved_identity_refuses_to_run(
    world, reap, agents, make_worker
):
    mine, theirs = agents("mine"), agents("theirs")
    mine.start()
    foreign = lease_task(theirs, name="foreign", resource="host:51")
    control = lease_task(mine, name="control", resource="host:52")
    wait_until(lambda: reload(control).state == "succeeded", "the control task", WAIT)
    time.sleep(10)  # more polls of the running agent
    reload(foreign)
    assert (foreign.state, foreign.last_offered_at) == ("pending", None)
    assert mine.marker("foreign") is None and not mine.runs("foreign")

    # The state directory is copied to another host: the machine ID differs from the enrolled one.
    mine.stop()
    record = mine.state / "enrolment.json"
    original = record.read_text()
    before = journal(mine)
    moved = json.loads(original)
    moved["machine_id"] = "f" * 32
    record.write_text(json.dumps(moved))
    mine.start()
    assert mine.proc is not None and mine.proc.wait(timeout=60) == 4
    assert "wrong_host" in mine.log() and journal(mine) == before  # journal untouched
    record.write_text(original)  # control: the right identity runs again
    mine.start()
    wait_until(lambda: mine.proc is not None and mine.proc.poll() is None, "the agent to run", 20)
    time.sleep(4)
    assert mine.proc.poll() is None


# --- 4. replay, and a response lost after completion (A04) -----------------------------------


@committed
def test_a04_a_replayed_task_has_no_second_effect(world, reap, agents, make_worker):
    w = world
    agent = agents()
    agent.start()
    make_worker()
    operation_id, workflow_id = run_operation(w, agent)
    assert outcome(workflow_id) == "succeeded" and len(agent.runs("m1")) == 1  # control
    task = the_task(operation_id)
    # The platform offers the same task again, as it does when it never heard the answer.
    AgentTask.objects.filter(pk=task.pk).update(state="pending", last_offered_at=None)
    wait_until(lambda: "already journalled" in agent.log(), "the agent to meet it again", WAIT)
    assert len(agent.runs("m1")) == 1 and agent.marker("m1") == str(task.pk)


@committed
def test_a04_a_result_lost_after_completion_is_reported_from_the_journal_not_run_again(
    world, reap, agents, make_worker, platform
):
    w = world
    agent = agents()
    agent.start()
    make_worker()
    operation_id, workflow_id = run_operation(w, agent, sleep_ms=6000)
    task = started(operation_id)
    platform.stop()  # the effect completes with nobody to tell
    wait_until(lambda: agent.marker("m1"), "the effect to finish with no platform", 40)
    # the marker is written before the journal records the result: kill only once it is durable
    wait_until(lambda: "succeeded#" in journal(agent), "the journal to record the result", 40)
    agent.kill9()  # and the process dies before it could say anything
    platform.start()
    assert reload(task).state != "succeeded"
    agent.start()  # the journal says succeeded and unacknowledged: report it, do not run it
    assert outcome(workflow_id) == "succeeded"
    assert states(reload(task)) == ["accepted", "started", "succeeded"]
    assert len(agent.runs("m1")) == 1 and agent.marker("m1") == str(task.pk)
    assert detail(w, operation_id)["state"] == "succeeded"


@committed
def test_disconnect_and_kill_mid_effect_is_reconciled_as_interrupted_never_run_again(
    world, reap, agents, make_worker
):
    w = world
    agent = agents()
    agent.start()
    make_worker()
    operation_id, workflow_id = run_operation(w, agent, sleep_ms=100_000)
    task = started(operation_id)
    agent.kill9()
    wait_phase(workflow_id, "waiting_for_agent")
    agent.start()
    assert outcome(workflow_id) == "needs_attention"
    task = reload(task)
    assert states(task) == ["accepted", "started", "failed/interrupted"]
    assert (task.status, task.attention_reason) == ("needs_attention", "interrupted")
    assert len(agent.runs("m1")) == 1 and agent.marker("m1") is None
    assert detail(w, operation_id)["state"] == "needs_attention"


# --- 5. stale fencing (A05) ---------------------------------------------------------------------


@committed
def test_a05_stale_generation_is_refused_at_the_host_and_never_a_success(
    world, reap, agents, make_worker
):
    w = world
    agent = agents()
    agent.start()
    make_worker()
    # The old worker keeps going after its lease expired and was swept.
    operation_id, workflow_id = run_operation(w, agent, name="old", sleep_ms=6000)
    task = started(operation_id)
    ResourceLease.objects.filter(resource=task.resource, released_at=None).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    assert leases.expire_leases() == 1
    assert outcome(workflow_id) == "needs_attention"
    task = reload(task)
    assert agent.marker("old") == str(
        task.pk
    )  # the host did it; the platform will not call it success
    assert task.results.get(state="succeeded").fence == "stale"
    assert (task.status, task.attention_reason) == ("needs_attention", "stale_fence")
    assert detail(w, operation_id)["state"] == "needs_attention"
    assert ResourceFence.objects.get(resource=task.resource).needs_reconciliation

    # After a person reconciles, the next holder gets a higher generation and runs (control)...
    leases.reconcile(w.admin, task.resource, "checked by hand")
    operation2, workflow2 = run_operation(w, agent, name="new")
    assert outcome(workflow2) == "succeeded"
    newer = the_task(operation2)
    assert newer.fencing_generation > task.fencing_generation
    # ...and a late task from the old generation is refused at the final execution boundary.
    late = lease_task(
        agent, name="late", resource=task.resource, generation=task.fencing_generation
    )
    equal = lease_task(
        agent, name="equal", resource=task.resource, generation=newer.fencing_generation
    )
    wait_until(lambda: reload(late).state == "rejected", "the stale task to be rejected", WAIT)
    wait_until(lambda: reload(equal).state == "succeeded", "the current task to run", WAIT)
    assert states(late) == ["rejected/stale_fence"]
    assert agent.marker("late") is None and not agent.runs("late")
    assert agent.marker("equal") == str(equal.pk)


# --- 6. the platform away while the agent works ------------------------------------------------


@committed
def test_platform_outage_the_agent_keeps_running_and_reports_the_work_afterwards(
    world, reap, agents, make_worker, platform
):
    w = world
    agent = agents()
    agent.start()
    worker = make_worker()
    operation_id, workflow_id = run_operation(w, agent, sleep_ms=12_000)
    task = started(operation_id)
    platform.stop()  # the web process and the worker are gone (the dispatcher runs on demand)
    worker.stop()
    before = journal(agent)
    wait_until(lambda: agent.marker("m1"), "the effect to finish during the outage", 40)
    time.sleep(8)
    assert agent.proc is not None and agent.proc.poll() is None  # the agent did not give up
    assert "results not delivered" in agent.log() or "request failed" in agent.log()
    assert f"{task.pk} noop.marker" in journal(agent) and before.startswith("journal schema 1")
    assert reload(task).state != "succeeded"

    platform.start()
    worker.start()
    assert outcome(workflow_id) == "succeeded"  # the backlog was reported; the workflow concludes
    assert states(reload(task)) == ["accepted", "started", "succeeded"]
    assert len(agent.runs("m1")) == 1
