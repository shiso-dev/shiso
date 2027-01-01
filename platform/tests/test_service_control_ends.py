"""Service control between the request and its end: the right is asked again before every step, an
operation that ended runs nothing later, the audit names the service and the result, and odd words
of an agent break nothing."""

from datetime import timedelta
from typing import Any

import pytest
from allauth.mfa.models import Authenticator
from allauth.mfa.utils import decrypt
from django.core.exceptions import PermissionDenied
from django.utils import timezone
from temporalio.exceptions import ApplicationError

from base.accounts.models import PersonCapability, User
from base.audit.models import AuditEvent
from base.tenancy.models import Environment
from base.tests.authority_helpers import grant
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.tests.mfa_helpers import clock, code_at
from base.tests.operations_helpers import env_target
from discovery.models import Relation, Resource
from discovery.read_serializers import resource_status
from fleet.agents import steps, tasks
from fleet.agents.models import AgentTask, AgentTaskResult
from fleet.agents.operation_recovery import fail_by_hand
from fleet.operations import approvals, services
from fleet.operations.models import Approval, Operation, PlanRevision, ResourceLease
from fleet.tests.agents_helpers import make_agent
from monitoring.tests.test_logs_known_server import Scanned, client
from workflows import activities
from workflows.tests.service_control_helpers import host, make_runtime, report, verb_op
from workflows.tests.service_control_helpers import one_connection as one_connection

pytestmark = pytest.mark.django_db
S = Operation.State
URL = "/api/v1/models/operations.operation/"


def two_services(world: Any, env: str = "A1-stg") -> None:
    h = host()
    make_agent(host=h)
    for name in ("a.service", "b.service"):
        make_runtime(h, name, [world.envs[env]])


def started(who: Any, world: Any, env: str = "A1-stg") -> tuple[Operation, list[dict[str, Any]]]:
    """A restart of two services that is running, with its steps."""
    op = verb_op(who, "restart", [env_target(world.envs[env])])
    if op.state == S.WAITING_FOR_APPROVAL:
        services.transition(op, S.QUEUED)
    services.transition(op, S.RUNNING)
    step = activities.run_action(str(op.pk))
    assert step is not None
    return op, step["steps"]


def approve(op: Operation, approver: Any) -> Approval:
    revision, now = PlanRevision.objects.get(operation=op), timezone.now()
    return Approval.objects.create(
        operation=op, plan_revision=revision, plan_digest=revision.digest, approver=approver,
        approved_at=now, expires_at=now + timedelta(hours=1),
    )  # fmt: skip


def done(op: Operation, step: dict[str, Any], *word: Any) -> dict[str, str]:
    report(steps.ensure_task(op, **step), *word)
    return activities.run_agent_task(str(op.pk), **step)


def nothing_starts(op: Operation, step: dict[str, Any]) -> None:
    """The step gets no task, and the operation ends as failed with nothing left behind."""
    before = AgentTask.objects.count()
    with pytest.raises(ApplicationError) as why:
        activities.run_agent_task(str(op.pk), **step)
    assert why.value.non_retryable
    assert AgentTask.objects.count() == before
    assert activities.finish(str(op.pk), "unsure", why.value.message) == "failed"
    assert not ResourceLease.objects.filter(operation=op, released_at=None).exists()


# --- the right is asked again just before a step runs ----------------------------------------


@pytest.mark.parametrize("after_step_one", [False, True])
@pytest.mark.parametrize("how", ["grant deleted", "deactivated", "a reader now"])
def test_a_person_who_lost_the_right_starts_no_further_step(world, how, after_step_one):
    two_services(world)
    dev = make_user("dev")
    held = grant(dev, "developer", client=world.a)
    op, plan = started(dev, world)
    if after_step_one:
        assert done(op, plan[0])["outcome"] == "succeeded"
    if how == "deactivated":
        User.objects.filter(pk=dev.pk).update(is_active=False)
    else:
        held.delete()
        if how == "a reader now":
            grant(dev, "functional_consultant", client=world.a)
    nothing_starts(op, plan[after_step_one])
    failed = AuditEvent.objects.get(action="operation.failed", target_id=str(op.pk))
    assert "permission" in failed.detail["reason"]


@pytest.mark.parametrize("how", ["approver lost the right", "approval ran out"])
def test_an_approval_that_no_longer_holds_starts_no_further_step(world, how):
    two_services(world, "A1-prod")
    boss, ops = make_admin("boss"), make_user("ops")
    grant(ops, "operations", client=world.a)
    op = verb_op(ops, "restart", [env_target(world.envs["A1-prod"])])
    approval = approve(op, boss)
    for state in (S.QUEUED, S.RUNNING):
        services.transition(op, state)
    plan = (activities.run_action(str(op.pk)) or {})["steps"]
    assert done(op, plan[0])["outcome"] == "succeeded"
    if how == "approval ran out":
        approval.expires_at = timezone.now() - timedelta(minutes=1)
        approval.save()
    else:
        boss.grants.all().delete()
    nothing_starts(op, plan[1])


def test_the_approver_answers_for_a_requester_who_left(world):
    two_services(world, "A1-prod")
    ops = make_user("ops")
    held = grant(ops, "operations", client=world.a)
    op = verb_op(ops, "restart", [env_target(world.envs["A1-prod"])])
    approve(op, make_admin("boss"))
    for state in (S.QUEUED, S.RUNNING):
        services.transition(op, state)
    held.delete()
    plan = (activities.run_action(str(op.pk)) or {})["steps"]
    assert done(op, plan[0])["outcome"] == "succeeded"


def test_a_service_that_changes_between_two_steps_is_not_touched(world):
    two_services(world)
    op, plan = started(make_admin(), world)
    assert done(op, plan[0])["outcome"] == "succeeded"
    databases = Relation.objects.filter(source__name="b.service", kind="serves").values("target")
    Resource.objects.filter(pk__in=databases).update(environment=world.envs["A1-prod"])
    nothing_starts(op, plan[1])


# --- what is shown as failed never runs later ------------------------------------------------


def test_a_task_nobody_fetched_is_withdrawn_when_its_operation_fails(world):
    two_services(world)
    op, plan = started(make_admin(), world)
    task = steps.ensure_task(op, **plan[0])
    assert activities.finish(str(op.pk), "unsure", "heartbeat timeout") == "failed"
    assert tasks.offer_next(task.agent) is None
    assert not ResourceLease.objects.filter(operation=op, released_at=None).exists()
    page = api_as(op.principal).get(f"{URL}{op.pk}").json()
    assert [step["state"] for step in page["steps"]] == ["not_run", "not_run"]


def test_a_task_the_agent_fetched_still_needs_attention(world):
    two_services(world)
    op, plan = started(make_admin(), world)
    task = steps.ensure_task(op, **plan[0])
    assert tasks.offer_next(task.agent)
    assert activities.finish(str(op.pk), "unsure", "heartbeat timeout") == "needs_attention"


def test_an_operation_closed_by_hand_is_not_offered_again(world):
    two_services(world)
    admin = make_admin()
    op, plan = started(admin, world)
    task = steps.ensure_task(op, **plan[0])
    assert tasks.offer_next(task.agent)
    activities.finish(str(op.pk), "unsure", "heartbeat timeout")
    fail_by_hand(admin, op, "looked at the server")
    assert "a.service (pending)" in row(op, "operation.failed_by_hand")["services"]
    AgentTask.objects.filter(pk=task.pk).update(  # it asks again after the time to re-offer
        last_offered_at=timezone.now() - 2 * tasks.REOFFER_AFTER
    )
    assert tasks.offer_next(task.agent) is None
    # whether it ran is not known, so the service stays reserved until somebody looked
    held = ResourceLease.objects.filter(operation=op, released_at=None)
    assert [lease.resource for lease in held] == [plan[0]["resource"]]


# --- the audit names the service and the result ----------------------------------------------


def row(op: Operation, action: str) -> dict[str, Any]:
    found: dict[str, Any] = AuditEvent.objects.get(action=action, target_id=str(op.pk)).detail
    return found


def test_the_audit_says_what_was_controlled_and_that_it_worked(world):
    two_services(world)
    op, plan = started(make_admin(), world)
    server = Resource.objects.get(name="a.service").host.name
    created = row(op, "operation.created")
    assert created["targets"] == f"environment {world.envs['A1-stg'].name}"
    assert created["services"] == f"{server}: a.service, {server}: b.service"
    for step in plan:
        done(op, step)
    activities.finish(str(op.pk), "succeeded", "")
    assert row(op, "operation.succeeded") == {
        "action_type": "core.service.restart",
        "services": f"{server}: a.service (succeeded), {server}: b.service (succeeded)",
    }


def test_the_audit_of_a_failure_half_way_says_what_each_service_did(world):
    two_services(world)
    op, plan = started(make_admin(), world)
    server = Resource.objects.get(name="a.service").host.name
    done(op, plan[0], "failed", "execution_error")
    activities.finish(str(op.pk), "failed", "failed: execution_error")
    detail = row(op, "operation.failed")
    assert detail["services"] == f"{server}: a.service (failed), {server}: b.service (not run)"
    assert detail["reason"] == "failed: execution_error"


def test_the_audit_of_an_unknown_outcome_names_the_service(world):
    two_services(world)
    op, plan = started(make_admin(), world)
    done(op, plan[0], "failed", "interrupted")
    assert "a.service (needs attention)" in row(op, "operation.needs_attention")["services"]


def test_a_request_without_the_right_leaves_an_audit_row(world):
    make_runtime(host(), "a.service", [world.envs["A1-prod"]])
    dev = make_user("dev")
    grant(dev, "developer", client=world.a)
    PersonCapability.objects.create(user=dev, capability="restart_service", level="none")
    with pytest.raises(PermissionDenied):
        verb_op(dev, "stop", [env_target(world.envs["A1-prod"])])
    denied = AuditEvent.objects.get(action="operation.create_denied")
    assert (denied.actor, denied.outcome) == (dev, "denied")


# --- odd words of an agent -------------------------------------------------------------------


@pytest.mark.parametrize("message", [{"a": 1}, 5, ["x"], True])
def test_a_message_that_is_no_text_is_left_out(world, message):
    two_services(world)
    admin = make_admin()
    op, plan = started(admin, world)
    done(op, plan[0], "failed", "execution_error", {"message": message})
    page = api_as(admin).get(f"{URL}{op.pk}")
    assert page.status_code == 200 and "message" not in page.json()["steps"][0]


def test_a_message_is_cleaned_and_cut_like_other_errors(world):
    two_services(world)
    admin = make_admin()
    op, plan = started(admin, world)
    said = "password=hunter2 postgres://odoo:pw123@db/odoo " + "x" * 5000
    done(op, plan[0], "failed", "execution_error", {"message": said})
    shown = api_as(admin).get(f"{URL}{op.pk}").json()["steps"][0]["message"]
    assert "hunter2" not in shown and "pw123" not in shown and len(shown) == 500


@pytest.mark.parametrize("word", ["succeeded", "failed"])
@pytest.mark.parametrize("after", ["gone", ["x"], 7, {"state": {"x": 1}}])
def test_a_state_that_cannot_be_read_is_unknown(world, word, after):
    two_services(world)
    op, plan = started(make_admin(), world)
    task = steps.ensure_task(op, **plan[0])
    for seq, state in enumerate(("accepted", "started", word), start=1):
        body = {"task_id": str(task.pk), "state": state, "journal_seq": seq,
                "output": {"after": after} if state == word else None,
                "error_code": "execution_error" if state == "failed" else None}  # fmt: skip
        tasks.record_result(task.agent, str(task.pk), body)
    AgentTask.objects.filter(pk=task.pk).update(last_offered_at=timezone.now())
    assert activities.run_agent_task(str(op.pk), **plan[0])["outcome"] == word
    assert resource_status(Resource.objects.get(name="a.service"))["state"] == "unknown"


# --- a slow stop, a late scan ----------------------------------------------------------------


def test_a_stop_that_is_still_going_on_needs_attention_and_keeps_its_lease(world):
    two_services(world)
    op, plan = started(make_admin(), world)
    after = {"active": False, "settled": False, "state": "deactivating/stop-sigterm", "since": ""}
    said = done(op, plan[0], "failed", "execution_error", {"message": "x", "after": after})
    assert said["outcome"] == "needs_attention"
    live = ResourceLease.objects.filter(operation=op, released_at=None)
    assert [lease.resource for lease in live] == [plan[0]["resource"]]
    # a service that keeps crashing is a plain failure, as before
    crash = {**after, "state": "activating/auto-restart"}
    h = host()
    make_agent(host=h)
    for name in ("c.service", "d.service"):
        make_runtime(h, name, [world.envs["B1-stg"]])
    other, again = started(make_admin("second"), world, "B1-stg")
    said = done(other, again[0], "failed", "execution_error", {"after": crash})
    assert said["outcome"] == "failed"


def test_a_scan_that_read_before_the_stop_does_not_undo_it(world):
    admin, env = make_admin(), world.envs["A1-stg"]
    server = Scanned({"admin": admin})
    server.scan(client("a"), {"a-odoo-1": ("db", "odoo")})
    server.adopt({"a-odoo-1": env})
    op = verb_op(admin, "stop", [env_target(env)])
    services.transition(op, S.RUNNING)
    step = activities.run_action(str(op.pk))
    assert step is not None
    done(op, step)

    def state_after_a_scan(step_ended: timedelta) -> str:
        AgentTaskResult.objects.update(received_at=timezone.now() + step_ended)
        server.scan(client("a"), {"a-odoo-1": ("db", "odoo")})
        found: str = Resource.objects.get(name="a/odoo").status["state"]
        return found

    assert state_after_a_scan(timedelta(minutes=1)) == "exited"  # the scan began before that
    assert state_after_a_scan(timedelta(minutes=-1)) == "running"  # started by hand since


# --- an approval that became necessary after the request --------------------------------------


def _asked_on_staging(world: Any, dev: Any) -> Operation:
    grant(dev, "developer", client=world.a)
    make_runtime(host(), "a.service", [world.envs["A1-stg"]])
    op: Operation = verb_op(dev, "restart", [env_target(world.envs["A1-stg"])])
    assert op.state == S.QUEUED
    return op


def waiting_for(person: Any, op: Operation) -> bool:
    """The person's own list of what needs attention shows the operation as waiting."""
    items = api_as(person).get("/api/v1/attention").json()["results"]
    return (str(op.pk), "waiting_for_approval") in [(i["id"], i["kind"]) for i in items]


@pytest.mark.parametrize("activity", ["load_authority", "begin_execution"])
@pytest.mark.parametrize("how", ["production now", "another environment on it"])
def test_an_operation_that_needs_approval_by_now_waits_for_it(world, how, activity):
    boss, op = make_admin("boss"), _asked_on_staging(world, make_user("dev"))
    assert not waiting_for(boss, op)
    if how == "production now":
        Environment.objects.filter(pk=world.envs["A1-stg"].pk).update(kind="production")
    else:
        Resource.objects.filter(kind="runtime").update(derived={"isolation": "needs_separation"})
    assert getattr(activities, activity)(str(op.pk), 0, 1) == "unknown_approval"
    op.refresh_from_db()
    assert op.state == S.WAITING_FOR_APPROVAL and waiting_for(boss, op)
    assert getattr(activities, activity)(str(op.pk), 0, 1) == "unknown_approval"  # delivered twice
    assert not AgentTask.objects.exists() and not ResourceLease.objects.exists()


def test_the_approval_that_came_later_lets_it_run(world):
    boss, op = make_admin("boss"), _asked_on_staging(world, make_user("dev"))
    Environment.objects.filter(pk=world.envs["A1-stg"].pk).update(kind="production")
    activities.load_authority(str(op.pk), 0, 1)
    approval = approve(op, boss)
    services.transition(op, S.QUEUED)
    assert activities.load_authority(str(op.pk), approval.pk, 2) == ""
    assert activities.begin_execution(str(op.pk), approval.pk, 2) == ""
    step = activities.run_action(str(op.pk))
    assert step and step["args"]["unit"] == "a.service"


def test_a_signal_without_an_approval_takes_nothing_from_an_approved_operation(world):
    boss, op = make_admin("boss"), _asked_on_staging(world, make_user("dev"))
    Environment.objects.filter(pk=world.envs["A1-stg"].pk).update(kind="production")
    approval = approve(op, boss)
    for activity in (activities.load_authority, activities.begin_execution):
        assert activity(str(op.pk), 0, 1) == "unknown_approval"
        op.refresh_from_db()
        assert op.state == S.QUEUED
    assert activities.begin_execution(str(op.pk), approval.pk, 2) == ""


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_an_operation_that_waits_can_be_decided_when_its_environment_is_staging_again(
    world, decision
):
    """It was asked for on production; nobody but its requester could end it otherwise. It may be
    production again when it runs, so approving asks for the code."""
    boss, env = make_admin("boss"), Environment.objects.filter(pk=world.envs["A1-stg"].pk)
    env.update(kind="production")
    make_runtime(host(), "a.service", [env.get()])
    op = verb_op(make_admin("asker"), "restart", [env_target(env.get())])
    assert op.state == S.WAITING_FOR_APPROVAL
    env.update(kind="staging")
    if decision == "reject":
        assert approvals.check_reject(approvals.approval_context(boss), op) is None
        return
    url = f"{URL}{op.pk}/actions/approve"
    body: dict[str, Any] = {"plan_revision": 1}
    response = api_as(boss).post(url, body, format="json")
    assert response.status_code == 400 and "two-step code" in response.json()["code"][0]
    assert not Approval.objects.exists()
    totp = Authenticator.objects.get(user=boss, type=Authenticator.Type.TOTP)
    with clock():
        body["code"] = code_at(decrypt(totp.data["secret"]))
        response = api_as(boss).post(url, body, format="json")
    assert response.status_code == 200, response.content
    approval = Approval.objects.get(operation=op)
    assert activities.load_authority(str(op.pk), approval.pk, 1) == ""
    assert activities.begin_execution(str(op.pk), approval.pk, 1) == ""
    step = activities.run_action(str(op.pk))
    assert step and step["args"]["unit"] == "a.service"
