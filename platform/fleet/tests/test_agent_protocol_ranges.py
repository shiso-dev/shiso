"""A7: the two protocol ranges (agent-v1.md section 3, decision 0036).

The platform accepts a wide range (an agent inside it authenticates, heartbeats and is given
observations) and gives mutations only to agents whose version on the wire is inside a narrower
one. v1 has both at (1, 1); these tests make them differ through the settings.
"""

import pytest
from django.core.exceptions import ValidationError

from base.tests.outbox_helpers import admin_and_client
from fleet.agents import protocol, steps
from fleet.agents.models import AgentTask
from fleet.agents.tasks import offer_next, record_result
from fleet.operations.models import ResourceLease

from .a5_steps_helpers import approved_operation, body
from .agents_helpers import make_agent, make_task

pytestmark = pytest.mark.django_db
admin_and_client = admin_and_client  # the fixture, imported for pytest to find


@pytest.fixture
def ranges(settings):
    """Accepted 1-2, mutations only at 2: an agent that speaks only v1 is outside the second."""
    settings.SHISO_AGENT_PROTOCOL_ACCEPTED = (1, 2)
    settings.SHISO_AGENT_PROTOCOL_MUTATION = (2, 2)


@pytest.mark.parametrize(
    ("accepted", "mutation", "agent", "common", "mutates"),
    [
        ((1, 1), (1, 1), (1, 1), 1, True),
        ((1, 2), (2, 2), (1, 1), 1, False),
        ((1, 2), (2, 2), (1, 2), 2, True),
        ((1, 2), (2, 2), (2, 5), 2, True),
        ((1, 3), (1, 2), (1, 5), 3, False),  # the version on the wire is the highest common one
        ((2, 3), (2, 3), (1, 1), None, False),  # no overlap at all
        ((1, 2), (1, 1), (2, 2), 2, False),
    ],
)
def test_the_version_on_the_wire_and_whether_it_may_mutate(
    settings, accepted, mutation, agent, common, mutates
):
    settings.SHISO_AGENT_PROTOCOL_ACCEPTED, settings.SHISO_AGENT_PROTOCOL_MUTATION = (
        accepted,
        mutation,
    )
    assert protocol.common_version(*agent) == common
    assert protocol.can_mutate(*agent) is mutates


def test_an_agent_outside_the_mutation_range_still_authenticates_and_heartbeats(ranges):
    agent, client = make_agent()  # protocol 1-1
    reply = client.post(
        "/agent/v1/heartbeat",
        {
            "agent_version": "0.1.0", "machine_id": "0123456789abcdef0123456789abcdef",
            "protocol": {"min": 1, "max": 1}, "clock_skew_ms": 0, "unfinished": [],
        },
    )  # fmt: skip
    assert reply.status_code == 200, reply.content
    assert reply.json()["protocol"] == {"min": 1, "max": 2}  # the accepted range
    assert reply["Shiso-Agent-Protocol"] == "2"


def test_a_version_outside_the_accepted_range_is_still_426_with_that_range(ranges):
    agent, client = make_agent()
    response = client.get("/agent/v1/tasks/next", version="3")
    assert response.status_code == 426
    assert response.json()["error"]["supported_protocol"] == {"min": 1, "max": 2}
    assert response["Shiso-Agent-Protocol-Supported"] == "1-2"


def test_a_mutation_is_not_issued_to_such_an_agent_but_an_observation_is(ranges):
    agent, _ = make_agent()
    with pytest.raises(ValidationError, match="agent_protocol_unsupported"):
        make_task(agent, type="noop.marker", generation=3)
    assert AgentTask.objects.count() == 0
    task = make_task(agent, type="host.facts", generation=0)
    assert task.protocol == 1  # the version on the wire for this agent


def test_the_envelope_carries_the_version_on_the_wire(ranges):
    agent, _ = make_agent()
    agent.protocol_max = 2  # speaks 1 and 2
    assert make_task(agent, type="noop.marker", generation=1).protocol == 2
    assert make_task(agent, type="host.facts", generation=0, step_id="s2").protocol == 2


def test_an_agent_with_no_common_version_gets_nothing_at_all(settings):
    settings.SHISO_AGENT_PROTOCOL_ACCEPTED = (2, 2)
    settings.SHISO_AGENT_PROTOCOL_MUTATION = (2, 2)
    agent, _ = make_agent()  # 1-1
    for kind in ("host.facts", "noop.marker"):
        with pytest.raises(ValidationError, match="agent_protocol_unsupported"):
            make_task(agent, type=kind, generation=0 if kind == "host.facts" else 1)


def test_a_queued_mutation_is_never_offered_but_observations_are(settings):
    agent, client = make_agent()
    mutation = make_task(agent, type="noop.marker", generation=3, step_id="m")
    observation = make_task(agent, type="host.facts", generation=0, step_id="o")
    settings.SHISO_AGENT_PROTOCOL_ACCEPTED = (1, 2)  # the platform changes its mind afterwards
    settings.SHISO_AGENT_PROTOCOL_MUTATION = (2, 2)
    first = client.get("/agent/v1/tasks/next", version="1")
    assert first.status_code == 200 and first.json()["task_id"] == str(observation.pk)
    assert client.get("/agent/v1/tasks/next", version="1").status_code == 204  # not the mutation
    assert offer_next(agent) is None
    assert AgentTask.objects.get(pk=mutation.pk).last_offered_at is None
    settings.SHISO_AGENT_PROTOCOL_MUTATION = (1, 1)  # and the agent can mutate again
    offered = offer_next(agent)
    assert offered is not None and offered.pk == mutation.pk


def test_a_mutation_result_from_such_an_agent_is_stored_but_never_a_success(settings):
    agent, client = make_agent()
    task = make_task(agent, type="noop.marker", generation=3)
    settings.SHISO_AGENT_PROTOCOL_ACCEPTED = (1, 2)
    settings.SHISO_AGENT_PROTOCOL_MUTATION = (2, 2)
    for seq, state in enumerate(["accepted", "started", "succeeded"], start=1):
        out = {"marker": "x"} if state == "succeeded" else None
        response = client.post(
            f"/agent/v1/tasks/{task.pk}/result", body(task, state, seq, output=out)
        )
        assert response.status_code == 200, response.content  # evidence is kept, not refused
    task.refresh_from_db()
    assert (task.state, task.needs_attention) == ("succeeded", True)
    assert task.attention_reason == "agent_protocol_unsupported"
    assert task.status == "needs_attention"  # what the workflow reads
    verdict = steps.verdict(task)
    assert (verdict.outcome, verdict.reason) == ("needs_attention", "agent_protocol_unsupported")


def test_an_observation_result_from_such_an_agent_is_an_ordinary_success(ranges):
    agent, _ = make_agent()
    task = make_task(agent, type="host.facts", generation=0)
    for seq, state in enumerate(["accepted", "started", "succeeded"], start=1):
        record_result(
            agent, str(task.pk), body(task, state, seq, output={"ok": 1} if seq == 3 else None)
        )
    task.refresh_from_db()
    assert (task.status, task.needs_attention) == ("succeeded", False)


def test_the_workflow_step_fails_with_a_clear_reason_and_leaves_no_lease(admin_and_client, ranges):
    admin, target = admin_and_client
    agent, _ = make_agent()
    operation = approved_operation(admin, target)
    with pytest.raises(ValidationError, match="agent_protocol_unsupported"):
        steps.ensure_task(
            operation, step_id="step-1", host_id=agent.host_id, task_type="noop.marker",
            args={"name": "m"}, resource="host:77",
        )  # fmt: skip
    assert not ResourceLease.objects.filter(resource="host:77").exists()
    assert not AgentTask.objects.filter(operation=operation).exists()


def test_the_admin_summary_says_whether_mutations_are_allowed(ranges):
    from fleet.agents import api

    agent, _ = make_agent()
    assert api._agent_summary(agent)["mutations_allowed"] is False  # type: ignore[index]
    agent.protocol_max = 2
    assert api._agent_summary(agent)["mutations_allowed"] is True  # type: ignore[index]


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"SHISO_AGENT_PROTOCOL_ACCEPTED": "1"}, "SHISO_AGENT_PROTOCOL_ACCEPTED must look like"),
        ({"SHISO_AGENT_PROTOCOL_ACCEPTED": "2-1"}, "must be min-max"),
        ({"SHISO_AGENT_PROTOCOL_ACCEPTED": "0-1"}, "must be min-max"),
        ({"SHISO_AGENT_PROTOCOL_MUTATION": "1-2"}, "must lie inside"),  # accepted is 1-1
        (
            {"SHISO_AGENT_PROTOCOL_ACCEPTED": "1-3", "SHISO_AGENT_PROTOCOL_MUTATION": "0-3"},
            "must be min-max",
        ),
    ],
)
def test_bad_protocol_ranges_stop_the_platform_at_startup(run_python, env, message):
    proc = run_python("from django.conf import settings; settings.SECRET_KEY", **env)
    assert proc.returncode != 0
    assert message in proc.stderr


def test_good_protocol_ranges_are_read_from_the_environment(run_python):
    code = (
        "from django.conf import settings as s; "
        "print(s.SHISO_AGENT_PROTOCOL_ACCEPTED, s.SHISO_AGENT_PROTOCOL_MUTATION)"
    )
    proc = run_python(
        code, SHISO_AGENT_PROTOCOL_ACCEPTED="1-3", SHISO_AGENT_PROTOCOL_MUTATION="2-3"
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "(1, 3) (2, 3)"


@pytest.mark.parametrize(
    "kind", ["discover.systemd", "discover.compose", "discover.odoo_files", "discover.edge"]
)
def test_each_discovery_type_runs_under_an_observation_only_range(ranges, kind):
    # A7 rule for C2: the mutation range excludes this agent, yet a discovery task is issued at
    # generation 0 (no lease), offered on tasks/next, and its result is an ordinary success.
    agent, client = make_agent()
    task = make_task(agent, type=kind, generation=0, args={})
    assert task.protocol == 1
    reply = client.get("/agent/v1/tasks/next")
    assert reply.status_code == 200 and reply.json()["task_id"] == str(task.pk)
    for seq, state in enumerate(["accepted", "started", "succeeded"], start=1):
        output: dict[str, object] | None = {"probes": {}} if seq == 3 else None
        record_result(agent, str(task.pk), body(task, state, seq, output=output))
    task.refresh_from_db()
    assert (task.status, task.needs_attention) == ("succeeded", False)
