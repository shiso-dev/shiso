"""One operation controls every Odoo service of an environment (decision 0170 point 6):
the plan and its order, the leases of all steps, the plan checked again, half-way failures."""

from typing import Any

import pytest
from django.conf import settings
from django.core.exceptions import ValidationError
from temporalio.exceptions import ApplicationError

from base.audit.models import AuditEvent
from base.tests.authority_helpers import grant
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.tests.operations_helpers import env_target
from discovery.models import Relation, Resource
from discovery.read_serializers import resource_status
from fleet.agents import steps
from fleet.agents.models import AgentTask, Host
from fleet.agents.operation_recovery import retry_blocker
from fleet.operations import leases, services
from fleet.operations.models import Operation, PlanRevision, ResourceFence, ResourceLease
from fleet.tests.agents_helpers import make_agent, make_operation
from workflows import activities

from .service_control_helpers import LEASE_TTL, RUNNING, host, make_runtime, report, verb_op
from .service_control_helpers import one_connection as one_connection

pytestmark = pytest.mark.django_db
S = Operation.State
UNITS = ["a.service", "b.service", "c.service"]


def effects(op: Operation) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = PlanRevision.objects.get(operation=op).content["effects"]
    return found


def three_services(world: Any, env: str = "A1-stg") -> Host:
    h = host()
    make_agent(host=h)
    for unit in ("b.service", "c.service", "a.service"):  # not in name order
        make_runtime(h, unit, [world.envs[env]])
    return h


def running(world: Any, verb: str = "stop") -> tuple[Operation, list[dict[str, Any]]]:
    """A running operation on three services, and the steps the workflow gets."""
    three_services(world)
    op = verb_op(make_admin(), verb, [env_target(world.envs["A1-stg"])])
    services.transition(op, S.RUNNING)
    step = activities.run_action(str(op.pk))
    assert step is not None
    return op, step["steps"]


def run_step(
    op: Operation,
    step: dict[str, Any],
    state: str = "succeeded",
    error: str | None = None,
    output: dict[str, Any] | None = None,
) -> dict[str, str]:
    task = steps.ensure_task(op, **step)
    report(task, state, error, output)
    return activities.run_agent_task(str(op.pk), **step)


def held(op: Operation) -> list[str]:
    live = ResourceLease.objects.filter(operation=op, released_at=None)
    names = [r.partition(".")[2] for r in live.values_list("resource", flat=True)]
    return sorted(name.removesuffix(".service") for name in names)


# --- the plan -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "verb, units", [("start", UNITS), ("restart", UNITS), ("stop", UNITS[::-1])]
)
def test_every_service_of_the_environment_is_a_step_and_a_stop_goes_backwards(world, verb, units):
    h = three_services(world)
    op = verb_op(make_admin(), verb, [env_target(world.envs["A1-stg"])])
    plan = effects(op)
    assert [e["args"]["unit"] for e in plan] == units
    assert [e["step_id"] for e in plan] == ["step-1", "step-2", "step-3"]
    assert [e["resource"] for e in plan] == [f"service:{h.pk}.{unit}" for unit in units]
    assert {e["task_type"] for e in plan} == {f"core.service.{verb}"}


def test_services_of_one_name_on_two_servers_have_a_fixed_order(world):
    hosts = [host(), host()]
    for h in reversed(hosts):
        make_runtime(h, "odoo.service", [world.envs["A1-stg"]])
    plan = effects(verb_op(make_admin(), "start", [env_target(world.envs["A1-stg"])]))
    assert [e["host_id"] for e in plan] == sorted(h.pk for h in hosts)


def test_a_start_names_the_probe_of_the_environment_and_a_stop_none(world):
    env = world.envs["A1-stg"]
    h = host()
    make_runtime(h, "a.service", [env])
    admin = make_admin()
    start = verb_op(admin, "start", [env_target(env)])
    assert effects(start)[0]["args"] == {
        "unit": "a.service", "probe": f"e{env.pk}", "wait_seconds": 120,
    }  # fmt: skip
    server = [{"type": "host", "id": h.pk}]
    assert effects(verb_op(admin, "restart", server, {"unit": "a.service"}))[0]["args"][
        "probe"
    ] == (f"e{env.pk}")
    assert effects(verb_op(admin, "stop", [env_target(env)]))[0]["args"] == {"unit": "a.service"}


@pytest.mark.parametrize("isolation", ["unknown", "same_project_not_approved"])
def test_one_service_that_is_not_own_makes_the_whole_operation_wait(world, isolation):
    make_runtime(host(), "a.service", [world.envs["A1-stg"]])
    make_runtime(host(), "b.service", [world.envs["A1-stg"]], isolation)
    target = [env_target(world.envs["A1-stg"])]
    if isolation == "unknown":
        assert verb_op(make_admin(), "stop", target).state == S.WAITING_FOR_APPROVAL
    else:
        with pytest.raises(ValidationError):
            verb_op(make_admin(), "stop", target)


def test_one_shared_service_refuses_the_whole_operation_before_any_row(world):
    make_runtime(host(), "a.service", [world.envs["A1-stg"]])
    make_runtime(host(), "b.service", [world.envs["A1-stg"], world.envs["B1-stg"]])
    with pytest.raises(ValidationError) as refused:
        verb_op(make_admin(), "stop", [env_target(world.envs["A1-stg"])])
    assert "b.service is shared" in str(refused.value) and "B1-stg" in str(refused.value)
    assert not Operation.objects.filter(action_type__startswith="core.").exists()
    assert not AgentTask.objects.exists() and not ResourceLease.objects.exists()


def test_the_affected_list_names_only_what_the_person_may_see(world):
    """S4: names of another client's environments never reach a scoped person."""
    shared = [world.envs[e] for e in ("A1-stg", "B1-stg", "B1-prod")]
    make_runtime(host(), "odoo-shared.service", shared)
    ops = make_user("ops")
    grant(ops, "operations", client=world.a)
    with pytest.raises(ValidationError) as refused:
        verb_op(ops, "restart", [env_target(world.envs["A1-stg"])])
    text = str(refused.value)
    assert "A1-stg" in text and "and 2 other environments that you cannot see" in text
    assert "B1-" not in text and world.b.name not in text and world.b1.name not in text


# --- leases ---------------------------------------------------------------------------------


def test_every_lease_is_taken_before_the_first_step(world):
    op, plan = running(world)
    assert held(op) == ["a", "b", "c"] and not AgentTask.objects.exists()
    assert activities.run_action(str(op.pk)) == {"steps": plan}  # a retry finds the same leases
    assert run_step(op, plan[0])["outcome"] == "succeeded"
    assert held(op) == ["a", "b"]  # each lease goes when its own step has a definite outcome


def test_another_operation_on_one_service_stops_everything_before_it_starts(world):
    h = three_services(world)
    leases.acquire(make_operation(), [f"service:{h.pk}.b.service"], LEASE_TTL)
    op = verb_op(make_admin(), "stop", [env_target(world.envs["A1-stg"])])
    services.transition(op, S.RUNNING)
    with pytest.raises(ApplicationError) as conflict:
        activities.run_action(str(op.pk))
    assert not conflict.value.non_retryable  # tried again, as a single step always was
    assert held(op) == [] and not AgentTask.objects.exists()


# --- half-way failures ----------------------------------------------------------------------


def test_a_failure_half_way_keeps_what_was_done_and_frees_the_rest(world):
    op, plan = running(world)
    run_step(op, plan[0])
    assert run_step(op, plan[1], "failed", "execution_error")["outcome"] == "failed"
    activities.finish(str(op.pk), "failed", "failed: execution_error")
    op.refresh_from_db()
    assert op.state == S.FAILED and held(op) == [] and op.result
    assert list(op.result["steps"]) == ["step-1"]
    assert op.result["steps"]["step-1"]["output"]["target"] == "c.service"
    assert not AgentTask.objects.filter(step_id="step-3").exists()
    assert not ResourceFence.objects.filter(needs_reconciliation=True).exists()
    data = api_as(op.principal).get(f"/api/v1/models/operations.operation/{op.pk}").json()
    assert [(s["service"], s["state"]) for s in data["steps"]] == [
        ("c.service", "succeeded"), ("b.service", "failed"), ("a.service", "not_run"),
    ]  # fmt: skip


def test_steps_issued_in_one_second_are_listed_in_their_order(world):
    op, plan = running(world)
    for step in plan:
        run_step(op, step)
    AgentTask.objects.filter(operation=op).update(issued_at=op.created_at)
    AgentTask.objects.filter(operation=op, step_id="step-1").update(step_id="step-10")
    data = api_as(op.principal).get(f"/api/v1/models/operations.operation/{op.pk}").json()
    assert [s["service"] for s in data["steps"]] == ["b.service", "a.service", "c.service"]


def test_the_same_action_again_completes_the_rest(world):
    op, plan = running(world)
    run_step(op, plan[0])
    run_step(op, plan[1], "failed", "execution_error")
    activities.finish(str(op.pk), "failed", "x")
    again = verb_op(op.principal, "stop", op.targets, key="again")
    services.transition(again, S.RUNNING)
    second = activities.run_action(str(again.pk))
    assert second is not None
    assert [run_step(again, step)["outcome"] for step in second["steps"]] == ["succeeded"] * 3
    activities.finish(str(again.pk), "succeeded", "")
    again.refresh_from_db()
    assert again.state == S.SUCCEEDED and len(again.result["steps"]) == 3


@pytest.mark.parametrize("state, error", [("rejected", "stale_fence"), ("failed", "interrupted")])
def test_an_unknown_step_needs_attention_and_only_its_own_lease_stays(world, state, error):
    op, plan = running(world)
    run_step(op, plan[0])
    assert run_step(op, plan[1], state, error)["outcome"] == "needs_attention"
    op.refresh_from_db()
    assert op.state == S.NEEDS_ATTENTION and held(op) == ["b"]


def test_a_later_step_that_never_got_a_task_is_a_plain_failure(world):
    """The server of step 2 lost its agent: step 1 was offered, but its outcome is recorded."""
    op, plan = running(world)
    run_step(op, plan[0])
    assert activities.finish(str(op.pk), "unsure", "The host has no active agent.") == "failed"
    assert held(op) == []


def test_a_step_that_was_offered_and_has_no_word_still_needs_attention(world):
    op, plan = running(world)
    run_step(op, plan[0])
    task = steps.ensure_task(op, **plan[1])
    AgentTask.objects.filter(pk=task.pk).update(last_offered_at=task.issued_at)
    assert activities.finish(str(op.pk), "unsure", "x") == "needs_attention"
    assert held(op) == ["b"]


def test_success_needs_the_result_of_every_step(world):
    op, plan = running(world)
    run_step(op, plan[0])
    with pytest.raises(ApplicationError):
        activities.finish(str(op.pk), "succeeded", "")


def test_a_repeated_step_writes_its_result_once(world):
    op, plan = running(world)
    run_step(op, plan[0])
    op.refresh_from_db()
    first = op.result
    activities.run_agent_task(str(op.pk), **plan[0])  # the worker died before it could say so
    op.refresh_from_db()
    assert op.result == first and AgentTask.objects.count() == 1


def test_one_service_keeps_the_single_step_and_the_single_result(world):
    h = host()
    make_agent(host=h)
    make_runtime(h, "a.service", [world.envs["A1-stg"]])
    op = verb_op(make_admin(), "stop", [env_target(world.envs["A1-stg"])])
    services.transition(op, S.RUNNING)
    step = activities.run_action(str(op.pk))
    assert step == {
        "step_id": "step-1", "task_type": "core.service.stop", "args": {"unit": "a.service"},
        "resource": f"service:{h.pk}.a.service", "host_id": h.pk,
    }  # fmt: skip
    run_step(op, step)
    op.refresh_from_db()
    assert set(op.result) == {"task_id", "type", "output"}


# --- the plan is checked again when it runs (S5) --------------------------------------------


def _share(world, runtime):
    runtime.derived["isolation"] = "needs_separation"
    runtime.save()


def _release(world, runtime):
    Resource.objects.filter(pk=runtime.pk).update(state="candidate")


def _move(world, runtime):
    databases = Relation.objects.filter(source=runtime, kind="serves").values("target")
    Resource.objects.filter(pk__in=databases).update(environment=world.envs["A2-stg"])


def _rename(world, runtime):
    runtime.attributes["unit"] = "other.service"
    runtime.save()


def _add(world, runtime):
    make_runtime(runtime.host, "new.service", [world.envs["A1-prod"]])


@pytest.mark.parametrize("change", [_share, _release, _move, _rename, _add])
def test_services_that_changed_after_the_approval_are_not_touched(world, change):
    runtime = make_runtime(host(), "a.service", [world.envs["A1-prod"]])
    op = verb_op(make_admin(), "stop", [env_target(world.envs["A1-prod"])])
    for state in (S.QUEUED, S.RUNNING):
        services.transition(op, state)
    change(world, runtime)
    with pytest.raises(ApplicationError) as refused:
        activities.run_action(str(op.pk))
    assert refused.value.non_retryable
    assert str(refused.value.message) == (
        "The services of this environment changed since the plan. Ask again."
    )
    assert not AgentTask.objects.exists() and not ResourceLease.objects.exists()
    activities.finish(str(op.pk), "failed", refused.value.message)
    failed = AuditEvent.objects.get(action="operation.failed")
    assert "changed since the plan" in failed.detail["reason"]


# --- the page is right at once --------------------------------------------------------------


def test_the_service_shows_the_state_the_agent_read_last(world):
    h = three_services(world)
    runtime = Resource.objects.get(name="c.service")
    runtime.status = {"active_state": "active", "sub_state": "running", "main_pid": 7,
                      "load_state": "loaded"}  # fmt: skip
    runtime.save()
    op = verb_op(make_admin(), "stop", [env_target(world.envs["A1-stg"])])
    services.transition(op, S.RUNNING)
    step = activities.run_action(str(op.pk))
    assert step is not None
    run_step(op, step["steps"][0])
    runtime.refresh_from_db()
    assert runtime.status == {
        "active_state": "inactive", "sub_state": "dead", "main_pid": 0, "load_state": "loaded",
    }  # fmt: skip
    assert Resource.objects.get(name="b.service", host=h).status == {}


FAILED = {"active": False, "settled": True, "state": "failed/failed", "since": "t3"}


@pytest.mark.parametrize(
    "state, error, output, shown, status",
    [
        # the agent read the state after it failed
        ("failed", "execution_error", {"message": "x", "after": FAILED}, "failed",
         {"active_state": "failed", "sub_state": "failed", "main_pid": 0}),
        # it may have acted, and nobody knows the state now
        ("failed", "execution_error", {"message": "x"}, "unknown",
         {"active_state": "unknown", "sub_state": ""}),
        ("failed", "timeout", None, "unknown", {"active_state": "unknown", "sub_state": ""}),
        ("failed", "interrupted", {"message": "x"}, "unknown",
         {"active_state": "unknown", "sub_state": ""}),
        # a refused task never started: the state is as it was
        ("rejected", "expired", None, "running", {"active_state": "active", "main_pid": 7}),
        ("rejected", "stale_fence", None, "running", {"active_state": "active", "main_pid": 7}),
    ],
)  # fmt: skip
def test_after_a_failed_step_the_service_never_shows_the_old_state(
    world, state, error, output, shown, status
):
    op, plan = running(world, "restart")
    runtime = Resource.objects.get(name="a.service")
    runtime.status = {"active_state": "active", "main_pid": 7, "load_state": "loaded"}
    runtime.save()
    run_step(op, plan[0], state, error, output)
    runtime.refresh_from_db()
    assert runtime.status == {**status, "load_state": "loaded"}
    assert resource_status(runtime)["state"] == shown


def test_a_step_without_a_word_shows_an_unknown_state_only_if_the_agent_was_asked(world):
    op, plan = running(world, "restart")
    Resource.objects.filter(kind="runtime").update(status={"active_state": "active"})
    tasks = [steps.ensure_task(op, **step) for step in plan[:2]]  # while the operation runs
    for step, task, offered in zip(plan, tasks, (True, False), strict=False):
        past = task.issued_at - 2 * steps.task_ttl()
        AgentTask.objects.filter(pk=task.pk).update(
            issued_at=past, expires_at=past + steps.task_ttl(),
            last_offered_at=past if offered else None,
        )  # fmt: skip
        activities.run_agent_task(str(op.pk), **step)
    asked, never_asked = (Resource.objects.get(name=n) for n in ("a.service", "b.service"))
    assert resource_status(asked)["state"] == "unknown"
    assert resource_status(never_asked)["state"] == "running"


def test_a_failed_container_step_shows_the_state_of_the_container(world):
    h = host()
    make_agent(host=h)
    runtime = make_runtime(h, "shop/odoo", [world.envs["A1-stg"]], flavor="compose")
    runtime.attributes = {"project": "shop", "service": "odoo"}
    runtime.status = {"state": "running", "container": "shop-odoo-1", "containers": 1}
    runtime.save()
    op = verb_op(make_admin(), "restart", [env_target(world.envs["A1-stg"])])
    services.transition(op, S.RUNNING)
    step = activities.run_action(str(op.pk))
    assert step is not None
    after = {"active": False, "settled": True, "state": "exited", "since": "t3"}
    run_step(op, step, "failed", "execution_error", {"message": "x", "after": after})
    runtime.refresh_from_db()
    assert runtime.status == {"state": "exited", "container": "shop-odoo-1", "containers": 1}


def test_a_failed_step_says_why_to_those_who_may_read_technical_detail(world):
    op, plan = running(world, "restart")
    why = f"it runs, but Odoo did not answer in 120 s {settings.SECRET_KEY}"
    run_step(op, plan[0], "failed", "execution_error", {"message": why, "after": RUNNING})
    activities.finish(str(op.pk), "failed", "failed: execution_error")
    url = f"/api/v1/models/operations.operation/{op.pk}"
    failed, *rest = api_as(op.principal).get(url).json()["steps"]
    assert failed["message"] == "it runs, but Odoo did not answer in 120 s ***"
    assert not any("message" in step for step in rest)
    reader = make_user("reader")
    grant(reader, "functional_consultant", client=world.a)
    assert "did not answer" not in api_as(reader).get(url).content.decode()


def test_a_failed_service_action_is_not_retried_but_asked_for_again(world):
    op, plan = running(world)
    run_step(op, plan[0], "failed", "execution_error")
    activities.finish(str(op.pk), "failed", "failed: execution_error")
    op.refresh_from_db()
    assert "Ask for the action again" in str(retry_blocker(op))


def test_a_scoped_person_reads_no_step_of_an_operation_on_a_whole_server(world):
    """S11: a server holds the services of several clients."""
    h = host()
    make_runtime(h, "b-secret.service", [world.envs["B1-stg"]])
    server = [{"type": "host", "id": h.pk}]
    op = verb_op(make_admin(), "stop", server, {"unit": "b-secret.service"})
    ops = make_user("ops")
    grant(ops, "operations", client=world.a)
    one = api_as(ops).get(f"/api/v1/models/operations.operation/{op.pk}")
    many = api_as(ops).get("/api/v1/models/operations.operation/")
    assert one.status_code == 404
    assert many.status_code == 200 and "b-secret" not in many.content.decode()
