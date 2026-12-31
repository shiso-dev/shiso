"""A job on a server that runs for hours, as an ordinary operation: who may start and stop it, how
long it holds its service, whose answers count, and how it ends. The agent is played by the test."""

from datetime import timedelta
from typing import Any

import pytest
from django.core.exceptions import ImproperlyConfigured, PermissionDenied, ValidationError
from django.db.models.signals import post_init
from django.utils import timezone
from temporalio.exceptions import ApplicationError

from base.accounts.services import system_actor
from base.audit.models import AuditEvent
from base.tests.authority_helpers import grant
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.view_engine.registry import declarations
from fleet.agents import job_watch, operation_recovery, steps
from fleet.agents.models import Agent, AgentTask, AgentTaskResult
from fleet.agents.protocol import ProtocolError
from fleet.agents.tasks import offer_next, record_result
from fleet.operations import approvals, decisions, leases, services
from fleet.operations.actions import ACTIONS, register
from fleet.operations.models import Approval, Operation, OutboxEvent, ResourceFence, ResourceLease
from fleet.tests.agents_helpers import make_agent, make_operation
from workflows import activities

from .long_job_helpers import (
    KEY,
    LONGEST,
    OTHER_RUN,
    RUN,
    answer,
    ask_for,
    done,
    job_action,
    started,
    state,
    tasks,
    tell,
)  # fmt: skip
from .service_control_helpers import host
from .service_control_helpers import one_connection as one_connection

pytestmark = pytest.mark.django_db
S = Operation.State


@pytest.fixture
def server(world: Any, monkeypatch: Any) -> Any:
    """A server with an agent, and the job as an action that a module brought."""
    monkeypatch.setattr(activities, "ANSWER_SECONDS", 0, raising=False)  # one look, no waiting
    found = host()
    make_agent(host=found)
    declarations()  # loaded once in a process: before the made-up action, or it stays in the views
    monkeypatch.setitem(ACTIONS, KEY, job_action(found))
    return found


def begin(user: Any, env: Any, key: str = "k") -> tuple[Operation, list[dict[str, Any]]]:
    operation = ask_for(user, env, key)
    services.transition(operation, S.RUNNING)
    planned: Any = activities.run_action(str(operation.pk))
    return operation, planned.get("steps", [planned])


def run_start(op: Operation, step: dict[str, Any], output: Any = None, error: Any = None) -> Any:
    given = {k: v for k, v in step.items() if k != "watch"}
    task = steps.ensure_task(op, **given)
    answer(task, output or (None if error else started()), error)
    return activities.run_agent_task(str(op.pk), **given)


def look(op: Operation, step: str = "step-1", last: bool = False) -> dict[str, str]:
    said: dict[str, str] = activities.watch_job(str(op.pk), step, last)
    return said


def running(user: Any, env: Any) -> Operation:
    """A job that has started, with its first question asked."""
    op, planned = begin(user, env)
    assert run_start(op, planned[0])["outcome"] == "succeeded"
    assert look(op)["outcome"] == "running"
    return op


def reload(op: Operation) -> Operation:
    return Operation.objects.get(pk=op.pk)


def holds(op: Operation) -> bool:
    return ResourceLease.objects.filter(operation=op, released_at=None).exists()


def run_out(task: AgentTask, fetched: bool) -> None:
    """The time for an answer is over."""
    past = timezone.now() - timedelta(hours=1)
    AgentTask.objects.filter(pk=task.pk).update(
        issued_at=past - timedelta(hours=1), expires_at=past,
        last_offered_at=past if fetched else None,
    )  # fmt: skip


def cancel(user: Any, op: Operation) -> Operation:
    return decisions.cancel(user, op, "it slows Odoo down")


# --- who may start and stop it --------------------------------------------------------------


def test_a_person_of_another_client_neither_starts_nor_stops_it(world, server):
    stranger = make_user("stranger")
    grant(stranger, "operations", client=world.b)
    with pytest.raises(ValidationError):  # the same words as for an environment that is not there
        ask_for(stranger, world.envs["A1-stg"])
    op = running(make_admin(), world.envs["A1-stg"])
    with pytest.raises(PermissionDenied):
        cancel(stranger, op)
    assert reload(op).state == S.RUNNING and not tasks(op, "cancel")


def test_a_person_without_the_permission_reads_the_words_of_the_action(world, server):
    consultant = make_user("fc")
    grant(consultant, "functional_consultant", client=world.a)
    with pytest.raises(PermissionDenied, match="does not allow the nightly job here"):
        ask_for(consultant, world.envs["A1-prod"])


def test_the_right_and_the_approval_are_needed_at_the_start(world, server, monkeypatch):
    dev = make_user("dev")
    given = grant(dev, "developer", client=world.a)
    op, planned = begin(dev, world.envs["A1-stg"])
    given.delete()
    with pytest.raises(ApplicationError):
        activities.run_agent_task(str(op.pk), **{k: v for k, v in planned[0].items()
                                                 if k != "watch"})  # fmt: skip
    assert not AgentTask.objects.filter(operation=op).exists()


def test_nobody_who_loses_the_right_later_ends_the_watching(world, server):
    dev = make_user("dev")
    given = grant(dev, "developer", client=world.a)
    op = running(dev, world.envs["A1-stg"])
    given.delete()
    answer(tasks(op, "status")[0], state("running"))
    assert look(op)["outcome"] == "running"
    asked = tasks(op, "status")
    assert len(asked) == 2
    assert {t.authority_ref for t in asked} == {tasks(op, "start")[0].authority_ref}
    answer(asked[1], done())
    assert look(op)["outcome"] == "succeeded"


def test_an_approval_that_runs_out_after_the_start_does_not_end_the_watching(
    world, server, monkeypatch
):
    monkeypatch.setitem(ACTIONS, KEY, job_action(server, requires_approval=True))
    admin = make_admin()
    op = ask_for(admin, world.envs["A1-stg"])
    approvals.approve_operation(admin, op, 1)
    services.transition(op, S.RUNNING)
    step: Any = activities.run_action(str(op.pk))
    assert run_start(op, step)["outcome"] == "succeeded"
    Approval.objects.filter(operation=op).update(expires_at=timezone.now())
    assert look(op)["outcome"] == "running"
    answer(tasks(op, "status")[0], done())
    assert look(op)["outcome"] == "succeeded"


def test_a_job_without_an_approval_goes_ahead_and_the_history_says_so(world, server):
    op = ask_for(make_admin(), world.envs["A1-prod"])
    go = OutboxEvent.objects.get(operation=op, kind="approval_signal")  # its workflow waits for it
    assert go.payload["approval_id"] == 0 and op.state == S.QUEUED
    assert activities.load_authority(str(op.pk), 0, 1) == ""
    created = AuditEvent.objects.get(action="operation.created", target_id=str(op.pk))
    assert created.detail["approval"] == "approval not required"


# --- the service belongs to the job until its end is known ----------------------------------


def test_the_service_is_held_from_the_start_to_the_end(world, server):
    admin = make_admin()
    op = running(admin, world.envs["A1-stg"])
    lease = ResourceLease.objects.get(operation=op, released_at=None)
    assert lease.expires_at - lease.acquired_at > timedelta(seconds=LONGEST)
    other = make_operation()
    with pytest.raises(leases.LeaseConflict):  # what a restart by somebody else meets
        leases.acquire(other, [lease.resource], timedelta(minutes=1))
    answer(tasks(op, "status")[0], done())
    assert look(op)["outcome"] == "succeeded"
    activities.finish(str(op.pk), "succeeded", "")
    assert reload(op).state == S.SUCCEEDED and not holds(op)
    assert leases.acquire(other, [lease.resource], timedelta(minutes=1))


def test_a_job_that_is_asked_for_twice_starts_once(world, server):
    admin = make_admin()
    first = running(admin, world.envs["A1-stg"])
    assert ask_for(admin, world.envs["A1-stg"]).pk == first.pk  # the same request again
    second = ask_for(admin, world.envs["A1-stg"], "another")
    services.transition(second, S.RUNNING)
    with pytest.raises(ApplicationError) as refused:
        activities.run_action(str(second.pk))
    assert not refused.value.non_retryable  # it waits for its turn
    assert not AgentTask.objects.filter(operation=second).exists()


def test_a_run_that_somebody_else_started_is_neither_watched_nor_stopped(world, server):
    op, planned = begin(make_admin(), world.envs["A1-stg"])
    said = run_start(op, planned[0], started(OTHER_RUN, "already_running"))
    assert said["outcome"] == "failed" and "another run" in said["reason"].lower()
    activities.finish(str(op.pk), "failed", said["reason"])
    assert reload(op).state == S.FAILED and not holds(op)
    assert not tasks(op, "status") and not tasks(op, "cancel")


@pytest.mark.parametrize(
    "output", [{}, started("x"), started(cursor="-x"), started(result="maybe")]
)
def test_a_start_that_cannot_be_read_needs_a_person(world, server, output):
    op, planned = begin(make_admin(), world.envs["A1-stg"])
    task_output = output or {"nothing": True}
    assert run_start(op, planned[0], task_output)["outcome"] == "needs_attention"
    assert holds(op)  # it may run


def test_a_start_that_failed_after_the_job_began_needs_a_person(world, server):
    op, planned = begin(make_admin(), world.envs["A1-stg"])
    said = run_start(op, planned[0], {"message": "x", "may_run": True}, "execution_error")
    assert said["outcome"] == "needs_attention" and holds(op)


def test_a_start_that_failed_cleanly_gives_the_service_back(world, server):
    op, planned = begin(make_admin(), world.envs["A1-stg"])
    said = run_start(op, planned[0], {"message": "x"}, "execution_error")
    assert said["outcome"] == "failed"
    activities.finish(str(op.pk), "failed", said["reason"])
    assert not holds(op)


def two_jobs(world: Any, server: Any, monkeypatch: Any) -> tuple[Any, Operation, list[Any]]:
    monkeypatch.setitem(ACTIONS, KEY, job_action(server, ("one", "two")))
    admin = make_admin()
    return admin, *begin(admin, world.envs["A1-stg"])


def test_two_jobs_of_one_service_hold_it_in_between_too(world, server, monkeypatch):
    _, op, planned = two_jobs(world, server, monkeypatch)
    lease = ResourceLease.objects.get(operation=op, released_at=None)
    assert lease.expires_at - lease.acquired_at > 2 * timedelta(seconds=LONGEST)
    for number in (1, 2):
        run_start(op, planned[number - 1])
        look(op, f"step-{number}")
        answer(tasks(op, "status")[-1], done())
        assert look(op, f"step-{number}")["outcome"] == "succeeded"
        assert ResourceLease.objects.get(operation=op, released_at=None).pk == lease.pk
    activities.finish(str(op.pk), "succeeded", "")
    assert reload(op).state == S.SUCCEEDED and not holds(op)
    result = reload(op).result
    assert result and {s["output"]["state"] for s in result["steps"].values()} == {"done"}


def lease_ends(op: Operation, left: timedelta) -> None:
    ResourceLease.objects.filter(operation=op, released_at=None).update(
        expires_at=timezone.now() + left
    )


@pytest.mark.parametrize("left", [timedelta(hours=4), -timedelta(minutes=1)])
def test_a_job_that_starts_late_holds_the_service_for_its_own_whole_time(
    world, server, monkeypatch, left
):
    """SHISO was off for hours between two jobs, and nothing has ended the lease yet."""
    admin, op, planned = two_jobs(world, server, monkeypatch)
    run_start(op, planned[0])
    look(op)
    answer(tasks(op, "status")[0], done())
    assert look(op)["outcome"] == "succeeded"
    lease_ends(op, left)
    assert run_start(op, planned[1])["outcome"] == "succeeded"
    lease = ResourceLease.objects.get(operation=op, released_at=None)
    assert lease.expires_at - timezone.now() > timedelta(seconds=LONGEST)
    cancel(admin, op)
    look(op, "step-2")
    assert len(tasks(op, "cancel")) == 1  # the request needs the lease


def test_a_lease_that_was_ended_between_two_jobs_starts_nothing_and_blocks_nothing(
    world, server, monkeypatch
):
    _, op, planned = two_jobs(world, server, monkeypatch)
    run_start(op, planned[0])
    look(op)
    answer(tasks(op, "status")[0], done())
    look(op)
    lease_ends(op, timedelta(0))
    assert leases.expire_leases() == 1
    second = {k: v for k, v in planned[1].items() if k != "watch"}
    with pytest.raises(ApplicationError):
        activities.run_agent_task(str(op.pk), **second)
    assert len(tasks(op, "start")) == 1
    assert activities.finish(str(op.pk), "unsure", "no lease") == "failed"
    assert not ResourceFence.objects.filter(needs_reconciliation=True).exists()


@pytest.mark.parametrize("word", ["done", "failed"])
def test_an_end_that_is_heard_after_the_lease_ran_out_frees_the_service(world, server, word):
    op = running(make_admin(), world.envs["A1-stg"])
    lease_ends(op, timedelta(0))
    assert leases.expire_leases() == 1
    answer(tasks(op, "status")[0], state(word))
    said = look(op)
    activities.finish(str(op.pk), said["outcome"], said["reason"])
    fence = ResourceFence.objects.get(resource__endswith="odoo.service")
    assert not fence.needs_reconciliation and not fence.reconciliation_reason
    assert leases.acquire(make_operation(), [fence.resource], timedelta(minutes=1))
    freed = AuditEvent.objects.get(action="lease.reconciled")
    assert freed.actor == system_actor() and freed.detail["resource"] == fence.resource


def test_an_end_does_not_free_what_another_operation_left_behind(world, server):
    admin = make_admin()
    op = running(admin, world.envs["A1-stg"])
    lease_ends(op, timedelta(0))
    leases.expire_leases()
    resource = ResourceLease.objects.get(operation=op).resource
    leases.reconcile(admin, resource, "nothing runs there")
    other = make_operation()
    leases.acquire(other, [resource], timedelta(minutes=1))
    lease_ends(other, timedelta(0))
    leases.expire_leases()
    answer(tasks(op, "status")[0], done())
    look(op)
    activities.finish(str(op.pk), "succeeded", "")
    assert ResourceFence.objects.get(resource=resource).needs_reconciliation


def test_what_broke_after_the_end_was_heard_is_no_unknown_job(world, server):
    op = running(make_admin(), world.envs["A1-stg"])
    answer(tasks(op, "status")[0], done())
    look(op)
    assert activities.finish(str(op.pk), "unsure", "the worker broke") == "failed"
    assert not holds(op)


def test_a_watch_that_would_change_something_starts_nothing(world, server, monkeypatch):
    good = ACTIONS[KEY].plan

    def plan(*of: Any) -> list[dict[str, Any]]:
        (step,) = good(*of)
        return [{**step, "watch": {**step["watch"], "task_type": "core.backup.cancel"}}]

    monkeypatch.setitem(ACTIONS, KEY, job_action(server, plan=plan))
    op = ask_for(make_admin(), world.envs["A1-stg"])
    services.transition(op, S.RUNNING)
    with pytest.raises(ApplicationError, match=r"core\.backup\.cancel") as refused:
        activities.run_action(str(op.pk))
    assert refused.value.non_retryable and not holds(op)


def test_what_broke_between_two_jobs_is_no_unknown_job(world, server, monkeypatch):
    """The first job's questions are no steps without a word."""
    _, op, planned = two_jobs(world, server, monkeypatch)
    run_start(op, planned[0])
    look(op)
    answer(tasks(op, "status")[0], done())
    look(op)
    assert activities.finish(str(op.pk), "unsure", "the worker broke") == "failed"
    assert not holds(op)


# --- whose answer counts --------------------------------------------------------------------


@pytest.mark.parametrize(
    "output",
    [
        done(OTHER_RUN),
        {**done(), "invocation_id": None},
        {"state": "done"},
        state("Done, <b>really</b>"),
        {**done(), "cursor": "-rf /"},
        {**done(), "cursor": 5},
        {**done(), "state": ["done"]},
    ],
)
def test_an_answer_about_another_run_or_that_cannot_be_read_is_not_taken(world, server, output):
    op = running(make_admin(), world.envs["A1-stg"])
    answer(tasks(op, "status")[0], output)
    assert look(op)["outcome"] == "running"
    assert reload(op).result is None and holds(op)
    asked = tasks(op, "status")
    assert len(asked) == 2 and asked[1].args == asked[0].args  # asked again, from the same place


def test_another_server_cannot_answer(world, server):
    op = running(make_admin(), world.envs["A1-stg"])
    task = tasks(op, "status")[0]
    foreign, _ = make_agent()
    body = {"task_id": str(task.pk), "state": "accepted", "journal_seq": 1, "output": None,
            "error_code": None}  # fmt: skip
    with pytest.raises(ProtocolError) as refused:
        record_result(foreign, str(task.pk), body)
    assert refused.value.status_code == 404


def test_the_answer_to_another_operation_does_not_count(world, server):
    op = running(make_admin(), world.envs["A1-stg"])
    task = tasks(op, "status")[0]
    other = make_operation()
    AgentTask.objects.filter(pk=task.pk).update(operation=other)
    answer(task, done())
    assert look(op)["outcome"] == "running" and reload(op).result is None


def test_two_workers_ask_one_question_and_store_one_result(world, server):
    op = running(make_admin(), world.envs["A1-stg"])
    assert look(op)["outcome"] == "running"
    (task,) = tasks(op, "status")
    assert task.args == {"unit": "shiso-job-backup-one.service", "invocation_id": RUN,
                         "cursor": "s=1;i=1"}  # fmt: skip
    answer(task, done())
    assert look(op) == look(op) == {"outcome": "succeeded", "reason": ""}
    stored = reload(op).result
    assert stored and stored["task_id"] == str(task.pk) and stored["output"]["state"] == "done"
    assert len(tasks(op, "status")) == 1


def test_the_next_question_reads_on_from_the_last_answer(world, server):
    op = running(make_admin(), world.envs["A1-stg"])
    answer(tasks(op, "status")[0], state("running", files=1))
    look(op)
    assert tasks(op, "status")[1].args["cursor"] == "s=1;i=9"


def test_only_the_last_answer_is_read_however_many_there_are(world, server):
    op = running(make_admin(), world.envs["A1-stg"])
    for files in range(1, 7):
        answer(tasks(op, "status")[-1], state("running", files=files))
        look(op)
    read: list[Any] = []

    def count(instance: Any, **_: Any) -> None:
        read.append(instance.output)

    post_init.connect(count, sender=AgentTaskResult)
    try:
        assert job_watch.progress(op)["step-1"]["files"] == 6
        assert len(read) == 2  # the start's and the last
        read.clear()
        assert job_watch.end_of(op, "step-1") is None
        assert len(read) == 1  # the start's
    finally:
        post_init.disconnect(count, sender=AgentTaskResult)


@pytest.mark.parametrize("word", ["failed", "not_complete"])
def test_an_end_that_is_not_done_is_a_failure_and_its_words_stay(world, server, word):
    op = running(make_admin(), world.envs["A1-stg"])
    answer(tasks(op, "status")[0], state(word, error="storage_full"))
    said = look(op)
    assert said["outcome"] == "failed" and "storage_full" in said["reason"]
    activities.finish(str(op.pk), "failed", said["reason"])
    after = reload(op)
    assert after.state == S.FAILED and not holds(op)
    assert after.result and after.result["output"]["error"] == "storage_full"


# --- what the action does not believe is not stored -------------------------------------------

BAD = "Your password is wrong, call me"


def only_numbers(output: dict[str, Any]) -> dict[str, Any]:
    """The check of a module: it knows these fields and no text."""
    if "note" in output:
        raise ValidationError(BAD)
    return {k: output[k] for k in ("state", "invocation_id", "cursor", "files") if k in output}


@pytest.fixture
def checked(server: Any, monkeypatch: Any) -> None:
    monkeypatch.setitem(ACTIONS, KEY, job_action(server, check_answer=only_numbers))


def stored(op: Operation) -> str:
    """Everything that SHISO keeps about the operation."""
    results = AgentTaskResult.objects.filter(task__operation=op).values_list("output", flat=True)
    events = AuditEvent.objects.values_list("detail", flat=True)
    return str([reload(op).result, *results, *events])


def test_only_what_the_action_believes_is_stored(world, server, checked):
    op = running(make_admin(), world.envs["A1-stg"])
    answer(tasks(op, "status")[0], {**done(), "phase": "secret_word"})
    assert look(op)["outcome"] == "succeeded"
    result = reload(op).result
    assert result and result["output"] == only_numbers(done())
    assert "secret_word" not in stored(op)


@pytest.mark.parametrize("word", ["done", "not_complete", "failed"])
def test_an_end_that_the_action_refuses_is_a_failure_without_its_text(world, server, checked, word):
    op = running(make_admin(), world.envs["A1-stg"])
    answer(tasks(op, "status")[0], state(word, note=BAD, error="secret_word"))
    said = look(op)
    assert said == {"outcome": "failed", "reason": "The job ended: failed (answer_not_readable)"}
    activities.finish(str(op.pk), said["outcome"], said["reason"])
    assert reload(op).state == S.FAILED and not holds(op)
    assert BAD not in stored(op) and "secret_word" not in stored(op)


def test_a_job_goes_on_when_an_answer_in_between_is_refused(world, server, checked):
    op = running(make_admin(), world.envs["A1-stg"])
    answer(tasks(op, "status")[0], state("running", note=BAD))
    assert look(op)["outcome"] == "running" and holds(op)
    assert BAD not in stored(op)
    answer(tasks(op, "status")[1], done())
    assert look(op)["outcome"] == "succeeded"


@pytest.mark.parametrize("output", [{"note": BAD}, {**done(), "note": BAD, "cursor": "-x"}])
def test_a_refused_answer_that_names_no_run_ends_nothing(world, server, checked, output):
    op = running(make_admin(), world.envs["A1-stg"])
    answer(tasks(op, "status")[0], output)
    assert look(op)["outcome"] == "running" and len(tasks(op, "status")) == 2
    assert BAD not in stored(op)


def test_the_words_of_a_question_that_failed_are_not_stored_either(world, server, checked):
    op = running(make_admin(), world.envs["A1-stg"])
    answer(tasks(op, "status")[0], {"message": BAD}, "execution_error")
    assert look(op)["outcome"] == "running" and len(tasks(op, "status")) == 2
    assert BAD not in stored(op)


def test_the_same_refused_answer_twice_is_no_conflict(world, server, checked):
    op = running(make_admin(), world.envs["A1-stg"])
    task = tasks(op, "status")[0]
    tell(task, "accepted")
    tell(task, "started")
    body = {"task_id": str(task.pk), "state": "succeeded", "journal_seq": 9_999_999,
            "output": state("done", note=BAD), "error_code": None}  # fmt: skip
    said = [record_result(task.agent, str(task.pk), body)[0] for _ in range(2)]
    assert said == ["recorded", "duplicate"] and BAD not in stored(op)


def test_without_its_module_nothing_of_an_answer_is_stored(world, server, checked, monkeypatch):
    op = running(make_admin(), world.envs["A1-stg"])
    monkeypatch.delitem(ACTIONS, KEY)
    answer(tasks(op, "status")[0], {**done(), "note": BAD})
    assert BAD not in stored(op)


# --- the agent or SHISO is away -------------------------------------------------------------


def nothing_raised(op: Operation) -> None:
    assert not AgentTask.objects.filter(operation=op, needs_attention=True).exists()
    assert not AuditEvent.objects.filter(action__endswith="needs_attention").exists()
    assert reload(op).state == S.RUNNING and holds(op)


@pytest.mark.parametrize("fetched", [True, False])
def test_a_question_without_an_answer_marks_nothing(world, server, fetched):
    op = running(make_admin(), world.envs["A1-stg"])
    run_out(tasks(op, "status")[0], fetched)
    assert look(op)["outcome"] == "running"
    nothing_raised(op)
    answer(tasks(op, "status")[1], done())
    assert look(op)["outcome"] == "succeeded"


@pytest.mark.parametrize("error", ["interrupted", "execution_error"])
def test_a_restart_of_the_agent_in_the_middle_of_a_question_marks_nothing(world, server, error):
    op = running(make_admin(), world.envs["A1-stg"])
    answer(tasks(op, "status")[0], None, error)
    assert look(op)["outcome"] == "running" and len(tasks(op, "status")) == 2
    nothing_raised(op)


def test_a_server_whose_agent_is_gone_ends_with_a_person_never_as_a_success(world, server):
    op = running(make_admin(), world.envs["A1-stg"])
    run_out(tasks(op, "status")[0], True)
    Agent.objects.filter(host=server).update(revoked_at=timezone.now())
    assert look(op)["outcome"] == "running"
    nothing_raised(op)
    assert look(op, last=True)["outcome"] == "needs_attention"
    assert reload(op).state == S.NEEDS_ATTENTION and holds(op)
    with pytest.raises(ApplicationError):
        activities.finish(str(op.pk), "succeeded", "")
    ResourceLease.objects.filter(operation=op).update(expires_at=timezone.now())
    leases.expire_leases()
    assert ResourceFence.objects.get(resource__endswith="odoo.service").needs_reconciliation


def test_the_end_counts_also_when_it_is_heard_after_the_longest_time(world, server):
    """SHISO was off for a day: the first look finds the result."""
    op = running(make_admin(), world.envs["A1-stg"])
    answer(tasks(op, "status")[0], done())
    assert look(op, last=True)["outcome"] == "succeeded"


def test_what_nobody_fetched_does_not_give_the_service_of_a_running_job_back(world, server):
    admin = make_admin()
    op = running(admin, world.envs["A1-stg"])
    cancel(admin, op)
    look(op)
    assert tasks(op, "cancel") and tasks(op, "status")[0].last_offered_at is None
    assert activities.finish(str(op.pk), "unsure", "the worker broke") == "needs_attention"
    assert holds(op)


@pytest.mark.parametrize("unclear", ["the start", "the end"])
def test_after_closing_by_hand_a_person_frees_the_service_at_once(world, server, unclear):
    admin = make_admin()
    if unclear == "the start":
        op, planned = begin(admin, world.envs["A1-stg"])
        run_start(op, planned[0], {"nothing": True})
    else:
        op = running(admin, world.envs["A1-stg"])
        look(op, last=True)
    operation_recovery.fail_by_hand(admin, reload(op), "nobody knows")
    assert reload(op).state == S.FAILED
    resource = ResourceLease.objects.get(operation=op).resource
    other = make_operation()
    with pytest.raises(leases.LeaseConflict):  # the job may still run
        leases.acquire(other, [resource], timedelta(minutes=1))
    body = api_as(admin).get(f"/api/v1/models/operations.operation/{op.pk}").json()
    assert body["blocked_resources"] == [resource]
    assert body["actions"]["reconcile"]["allowed"] is True
    leases.reconcile(admin, resource, "the job has ended")
    assert leases.acquire(other, [resource], timedelta(minutes=1))


def test_a_late_word_of_a_lost_start_does_not_keep_the_service(world, server):
    """The start was given up as unheard; only then the agent says that another run is on."""
    admin = make_admin()
    op, planned = begin(admin, world.envs["A1-stg"])
    task = steps.ensure_task(op, **{k: v for k, v in planned[0].items() if k != "watch"})
    AgentTask.objects.filter(pk=task.pk).update(last_offered_at=timezone.now())
    steps.flag(task, "no_result")
    services.transition(op, S.NEEDS_ATTENTION)
    answer(task, started(OTHER_RUN, "already_running"))
    operation_recovery.fail_by_hand(admin, reload(op), "nobody knows")
    resource = ResourceLease.objects.get(operation=op).resource
    body = api_as(admin).get(f"/api/v1/models/operations.operation/{op.pk}").json()
    assert body["blocked_resources"] == [resource]
    leases.reconcile(admin, resource, "the job has ended")
    assert leases.acquire(make_operation(), [resource], timedelta(minutes=1))


# --- cancel ---------------------------------------------------------------------------------


def test_cancel_asks_the_job_and_its_end_decides(world, server):
    admin = make_admin()
    op = running(admin, world.envs["A1-stg"])
    assert cancel(admin, op).state == "canceling"
    assert reload(op).status == "Cancelling" and holds(op)  # type: ignore[attr-defined]
    assert OutboxEvent.objects.filter(operation=op, kind="cancel_signal").count() == 1
    asked = AuditEvent.objects.get(action="operation.cancel_requested", target_id=str(op.pk))
    assert asked.detail == {"reason": "it slows Odoo down"} and asked.actor_id == admin.pk
    assert look(op)["outcome"] == "running"
    (task,) = tasks(op, "cancel")
    assert task.args == {"unit": "shiso-job-backup-one.service", "invocation_id": RUN}
    start = tasks(op, "start")[0]
    assert (task.resource, task.fencing_generation) == (start.resource, start.fencing_generation)
    answer(task, {"result": "asked"})
    answer(tasks(op, "status")[0], state("failed", error="cancelled"))
    assert look(op)["outcome"] == "canceled" and len(tasks(op, "cancel")) == 1
    activities.finish(str(op.pk), "canceled", "")
    assert reload(op).state == S.CANCELED and not holds(op)


def test_a_job_that_was_faster_than_the_cancel_is_done(world, server):
    admin = make_admin()
    op = running(admin, world.envs["A1-stg"])
    cancel(admin, op)
    answer(tasks(op, "status")[0], done())
    assert look(op)["outcome"] == "succeeded"
    activities.finish(str(op.pk), "succeeded", "")
    assert reload(op).state == S.SUCCEEDED


def test_a_cancel_after_the_end_or_twice_is_refused(world, server):
    admin = make_admin()
    op = running(admin, world.envs["A1-stg"])
    cancel(admin, op)
    with pytest.raises(approvals.OperationConflict):
        cancel(admin, op)
    answer(tasks(op, "status")[0], done())
    look(op)
    activities.finish(str(op.pk), "succeeded", "")
    before = len(tasks(op, "cancel"))
    with pytest.raises(approvals.OperationConflict):
        cancel(admin, op)
    assert reload(op).state == S.SUCCEEDED and len(tasks(op, "cancel")) == before


def test_a_job_that_says_cancelled_though_nobody_asked_shiso_failed(world, server):
    op = running(make_admin(), world.envs["A1-stg"])
    answer(tasks(op, "status")[0], state("failed", error="cancelled"))
    assert look(op)["outcome"] == "failed"


@pytest.mark.parametrize("how", ["expired", "interrupted", "execution_error"])
def test_a_cancel_the_agent_did_not_leave_is_sent_again(world, server, how):
    admin = make_admin()
    op = running(admin, world.envs["A1-stg"])
    cancel(admin, op)
    look(op)
    (task,) = tasks(op, "cancel")
    if how == "expired":
        run_out(task, True)
    else:
        answer(task, None, how)
    assert look(op)["outcome"] == "running"
    assert len(tasks(op, "cancel")) == 2 and reload(op).state == "canceling" and holds(op)


def test_a_cancel_before_the_job_was_started_starts_nothing(world, server):
    admin = make_admin()
    op, planned = begin(admin, world.envs["A1-stg"])
    cancel(admin, op)
    step = {k: v for k, v in planned[0].items() if k != "watch"}
    assert activities.run_agent_task(str(op.pk), **step)["outcome"] == "canceled"
    activities.finish(str(op.pk), "canceled", "")
    assert reload(op).state == S.CANCELED
    assert not AgentTask.objects.filter(operation=op).exists() and not holds(op)


def test_a_cancel_takes_a_start_back_that_the_agent_did_not_fetch(world, server):
    admin = make_admin()
    op, planned = begin(admin, world.envs["A1-stg"])
    step = {k: v for k, v in planned[0].items() if k != "watch"}
    task = steps.ensure_task(op, **step)
    cancel(admin, op)
    for _ in range(2):  # a repeated attempt says the same
        assert activities.run_agent_task(str(op.pk), **step)["outcome"] == "canceled"
    assert offer_next(task.agent) is None  # an agent that comes back starts nothing
    activities.finish(str(op.pk), "canceled", "")
    assert reload(op).state == S.CANCELED and not holds(op)


def test_a_start_that_was_fetched_before_the_cancel_still_counts(world, server):
    admin = make_admin()
    op, planned = begin(admin, world.envs["A1-stg"])
    step = {k: v for k, v in planned[0].items() if k != "watch"}
    task = steps.ensure_task(op, **step)
    assert offer_next(task.agent) == task
    cancel(admin, op)
    answer(task, started())
    assert activities.run_agent_task(str(op.pk), **step)["outcome"] == "succeeded"
    assert look(op)["outcome"] == "running" and len(tasks(op, "cancel")) == 1 and holds(op)


def test_a_cancel_nobody_read_is_not_offered_after_the_end(world, server):
    admin = make_admin()
    op = running(admin, world.envs["A1-stg"])
    cancel(admin, op)
    look(op)
    answer(tasks(op, "status")[0], done())
    assert look(op)["outcome"] == "succeeded"
    activities.finish(str(op.pk), "succeeded", "")
    assert offer_next(tasks(op, "cancel")[0].agent) is None


def test_after_a_cancel_no_further_job_starts(world, server, monkeypatch):
    admin, op, planned = two_jobs(world, server, monkeypatch)
    run_start(op, planned[0])
    look(op)
    cancel(admin, op)
    answer(tasks(op, "status")[0], done())
    assert look(op)["outcome"] == "succeeded"
    step = {k: v for k, v in planned[1].items() if k != "watch"}
    assert activities.run_agent_task(str(op.pk), **step)["outcome"] == "canceled"
    activities.finish(str(op.pk), "canceled", "")
    assert reload(op).state == S.CANCELED and len(tasks(op, "start")) == 1 and not holds(op)


def test_whoever_may_start_it_may_stop_it(world, server):
    op = running(make_admin(), world.envs["A1-stg"])
    dev, consultant = make_user("dev"), make_user("fc")
    grant(dev, "developer", client=world.a)
    grant(consultant, "functional_consultant", client=world.a)
    with pytest.raises(PermissionDenied):
        cancel(consultant, op)
    assert cancel(dev, op).state == "canceling"


def test_whoever_asked_but_may_no_longer_start_it_cannot_stop_it(world, server):
    dev = make_user("dev")
    given = grant(dev, "developer", client=world.a)
    op = running(dev, world.envs["A1-stg"])
    given.delete()
    grant(dev, "functional_consultant", client=world.a)
    with pytest.raises(PermissionDenied):
        cancel(dev, op)


def test_an_action_without_a_cancel_task_cannot_be_stopped_while_it_runs(
    world, server, monkeypatch
):
    monkeypatch.setitem(ACTIONS, KEY, job_action(server, cancel_task=""))
    admin = make_admin()
    op = running(admin, world.envs["A1-stg"])
    with pytest.raises(approvals.OperationConflict):
        cancel(admin, op)
    assert reload(op).state == S.RUNNING


def test_the_button_follows_the_same_rule(world, server):
    admin = make_admin()
    op = running(admin, world.envs["A1-stg"])
    url = f"/api/v1/models/operations.operation/{op.pk}"
    body = api_as(admin).get(url).json()
    assert body["can_cancel"] is True and body["actions"]["cancel"]["allowed"] is True
    cancel(admin, op)
    body = api_as(admin).get(url).json()
    assert body["can_cancel"] is False and body["status_look"]["label"] == "Cancelling"


# --- what a person sees, and what a module brings -------------------------------------------


def test_the_questions_are_no_steps_and_the_last_answer_is_the_progress(world, server):
    admin = make_admin()
    op = running(admin, world.envs["A1-stg"])
    for files in (1, 2):
        answer(tasks(op, "status")[-1], state("running", phase="copy", files=files, x="<b>"))
        look(op)
    tell(tasks(op, "status")[-1], "accepted")  # one is open
    shown = api_as(admin).get(f"/api/v1/models/operations.operation/{op.pk}").json()["steps"]
    assert [step["type"] for step in shown] == ["core.backup.start"]
    assert shown[0]["progress"] == {"state": "running", "phase": "copy", "files": 2}


def test_a_name_that_is_taken_stops_the_start_and_names_both_modules(world, server):
    mine = job_action(server)
    try:
        register("nightly.other", mine)
        assert ACTIONS["nightly.other"] is mine
        fleets = ACTIONS["host.discover"]
        for key, second in (("nightly.other", fleets), ("host.discover", mine)):
            first = ACTIONS[key]
            with pytest.raises(ImproperlyConfigured) as refused:
                register(key, second)
            text = str(refused.value)
            assert key in text and "fleet" in text and "workflows" in text
            assert ACTIONS[key] is first
    finally:
        ACTIONS.pop("nightly.other", None)


def test_a_module_may_register_its_own_operation_again(world, server):
    """Django calls `ready()` again when the list of apps is set again."""
    mine = job_action(server)
    try:
        register("nightly.other", mine)
        register("nightly.other", mine)
        assert ACTIONS["nightly.other"] is mine
    finally:
        ACTIONS.pop("nightly.other", None)


@pytest.mark.parametrize("at", [S.WAITING_FOR_APPROVAL, S.RUNNING, S.SUCCEEDED, S.NEEDS_ATTENTION])
def test_an_operation_of_a_module_that_is_gone_still_opens(world, server, monkeypatch, at):
    admin = make_admin()
    op = running(admin, world.envs["A1-stg"])
    Operation.objects.filter(pk=op.pk).update(state=at)
    monkeypatch.delitem(ACTIONS, KEY)
    api = api_as(admin)
    assert api.get(f"/api/v1/models/operations.operation/{op.pk}").status_code == 200
    assert api.get("/api/v1/models/operations.operation/").status_code == 200
    with pytest.raises(ValidationError, match="Unknown action type"):
        ask_for(admin, world.envs["A1-stg"], "again")
