"""The backups of one server run one after another, each with the memory that SHISO says: what waits
and what it holds, an end that is never known, and an older agent."""

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from django.utils import timezone
from temporalio import activity

from backup import services
from backup.models import Backup
from base.audit.models import AuditEvent
from base.tests.authority_helpers import api_as, grant
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import make_admin, make_user
from discovery.models import Resource
from fleet.agents import steps
from fleet.agents.models import AgentTask
from fleet.operations import decisions, leases
from fleet.operations.actions import ACTIONS
from fleet.operations.models import Operation, ResourceFence, ResourceLease
from fleet.tests.agents_helpers import make_agent, make_operation
from workflows import activities
from workflows.tests.long_job_helpers import OTHER_RUN, answer, started, tell
from workflows.tests.service_control_helpers import host, verb_op
from workflows.tests.service_control_helpers import one_connection as one_connection

from .backup_helpers import (
    KEY,
    NAME,
    OLDER,
    begin,
    effects,
    end,
    failed,
    finished,
    named,
    odoo,
    second_database,
    start,
    take,
    whole,
)  # fmt: skip

pytestmark = pytest.mark.django_db
S = Operation.State
WAIT = {"wait": True}
OPERATIONS = "/api/v1/models/operations.operation/"


@pytest.fixture
def boss() -> Any:
    return make_admin()


@pytest.fixture
def server(world: Any, monkeypatch: Any) -> Any:
    """One server with the Odoo of client A and that of client B."""
    monkeypatch.setattr(activities, "ANSWER_SECONDS", 0)
    on = host()
    make_agent(host=on)
    odoo([world.envs["A1-prod"]], "one.service", on)
    odoo([world.envs["B1-prod"]], "two.service", on)
    return SimpleNamespace(on=on, a=world.envs["A1-prod"], b=world.envs["B1-prod"], world=world)


def ask(operation: Operation) -> Any:
    """What the workflow asks first, and again while it waits."""
    activities.begin_execution(str(operation.pk), 0, 0)
    return activities.run_action(str(operation.pk))


def held(operation: Operation) -> set[str]:
    rows = ResourceLease.objects.filter(operation=operation, released_at=None)
    return set(rows.values_list("resource", flat=True))


def turn(server: Any) -> str:
    return f"jobs:{server.on.pk}"


def close(operation: Operation, verdict: dict[str, str]) -> None:
    activities.finish(str(operation.pk), verdict["outcome"], verdict["reason"])


def starts(operation: Operation) -> list[AgentTask]:
    rows = AgentTask.objects.filter(operation=operation, type="core.backup.start")
    return list(rows)


def shown(user: Any, operation: Operation) -> dict[str, Any]:
    said: dict[str, Any] = api_as(user).get(f"{OPERATIONS}{operation.pk}").data
    return said


# --- one after another ------------------------------------------------------------------------


def test_the_second_waits_holds_nothing_and_then_runs_with_its_own_memory(
    server, boss, monkeypatch
):
    sizes = {server.a.pk: 1024, server.b.pk: 512}
    action = replace(ACTIONS[KEY], job_memory=lambda op: sizes[op.targets[0]["id"]])
    monkeypatch.setitem(ACTIONS, KEY, action)
    first, second = take(boss, server.a), take(boss, server.b, "k2")
    step = begin(first)[0]
    assert held(first) == {f"service:{server.on.pk}.one.service", turn(server)}
    assert [ask(second) for _ in range(3)] == [WAIT] * 3
    assert held(second) == set() and not starts(second)
    # meanwhile somebody may restart its Odoo
    other = f"service:{server.on.pk}.two.service"
    restart = make_operation()
    leases.acquire(restart, [other], timedelta(minutes=5))
    leases.release(restart)
    start(first, step)
    assert ask(second) == WAIT
    close(first, end(first, finished()))
    planned: Any = ask(second)
    assert planned["resource"] == other and held(second) == {other, turn(server)}
    start(second, planned, started(OTHER_RUN))
    assert end(second, finished(OTHER_RUN, named("second22")))["outcome"] == "succeeded"
    assert [starts(op)[0].args["memory_mb"] for op in (first, second)] == [1024, 512]


def test_after_five_hours_the_next_has_its_whole_time(server, boss):
    first, second = take(boss, server.a), take(boss, server.b, "k2")
    start(first, begin(first)[0])
    ask(second)
    ResourceLease.objects.filter(operation=first).update(
        acquired_at=timezone.now() - timedelta(hours=5),
        expires_at=timezone.now() + timedelta(hours=1),
    )
    assert ask(second) == WAIT
    close(first, end(first, finished()))
    ask(second)
    for lease in ResourceLease.objects.filter(operation=second, released_at=None):
        assert lease.expires_at > timezone.now() + timedelta(hours=6)


def test_two_databases_of_one_environment_keep_the_turn_in_between(server, boss):
    Resource.objects.filter(name="two.service").delete()
    second_database(server.a)
    first, other = take(boss, server.a), take(boss, server.a, "k2")
    one, _ = begin(first)
    start(first, one)
    end(first, finished())
    assert turn(server) in held(first)
    row = Backup.objects.get(operation=first, step_id="step-2")
    text = api_as(boss).get(f"/api/v1/models/backup.backup/{row.pk}").data["text"]
    assert text == "The backup has not started yet."
    with pytest.raises(Exception, match="Resources unavailable"):  # the same Odoo: as before
        ask(other)


def test_only_the_jobs_wait_for_each_other(server, boss):
    """A restart of another Odoo neither waits for a backup nor holds one up; another server has a
    turn of its own; a service that somebody holds is still a conflict, not a wait."""
    first = take(boss, server.a)
    start(first, begin(first)[0])
    restart = verb_op(boss, "restart", [{"type": "environment", "id": server.b.pk}])
    Operation.objects.filter(pk=restart.pk).update(state=S.RUNNING)
    planned: Any = activities.run_action(str(restart.pk))
    assert planned["task_type"] == "core.service.restart"
    assert held(restart) == {planned["resource"]}
    second = take(boss, server.b, "k2")
    with pytest.raises(Exception, match="Resources unavailable"):
        ask(second)
    assert held(second) == set()
    elsewhere = server.world.envs["A1-stg"]
    odoo([elsewhere], "three.service")
    assert ask(take(boss, elsewhere, "k3"))["task_type"] == "core.backup.start"


def test_one_that_is_cancelled_while_it_waits_starts_nothing(server, boss):
    first, second = take(boss, server.a), take(boss, server.b, "k2")
    start(first, begin(first)[0])
    assert ask(second) == WAIT
    decisions.cancel(boss, second, "not tonight")
    # its services may have changed since: that is no reason to call it failed
    Resource.objects.filter(name="two.service").update(attributes={"unit": "renamed.service"})
    planned = ask(second)
    given = {k: planned[k] for k in ("step_id", "task_type", "args", "resource", "host_id")}
    verdict = activities.run_agent_task(str(second.pk), **given)
    assert verdict["outcome"] == "canceled"
    close(second, verdict)
    second.refresh_from_db()
    assert second.state == S.CANCELED and not held(second)
    assert not AgentTask.objects.filter(operation=second).exists()
    assert Backup.objects.get(operation=second).error == "cancelled"


@pytest.mark.parametrize("how", ["longest", "start", "worker"])
def test_an_end_that_is_never_known_does_not_stop_the_next(server, boss, how):
    first, second = take(boss, server.a), take(boss, server.b, "k2")
    step = begin(first)[0]
    if how == "start":
        no_word = {"message": "no word", "may_run": True}
        assert start(first, step, no_word, "execution_error")["outcome"] == "needs_attention"
    else:
        start(first, step)
        assert ask(second) == WAIT
    if how == "longest":
        said = activities.watch_job(str(first.pk), "step-1", True)
        assert said["outcome"] == "needs_attention"
    if how == "worker":  # nobody watched it any more: the sweep ends its leases
        assert leases.expire_leases(timezone.now() + timedelta(days=1)) == 2
    service = f"service:{server.on.pk}.one.service"
    waiting = ResourceFence.objects.filter(needs_reconciliation=True)
    assert set(waiting.values_list("resource", flat=True)) == (
        {service} if how == "worker" else set()
    )
    assert turn(server) not in held(first)
    assert ask(second)["task_type"] == "core.backup.start"
    if how == "worker":
        ended = AuditEvent.objects.filter(action="lease.expired")
        assert {e.detail["resource"] for e in ended} == {service, turn(server)}


# --- what the page says -------------------------------------------------------------------------


def test_the_page_says_what_the_step_waits_for(server, boss):
    first, second = take(boss, server.a), take(boss, server.b, "k2")
    start(first, begin(first)[0])
    ask(second)
    page = shown(boss, second)
    (step,) = page["steps"]
    assert step["note"] == f"Waiting for another job on {server.on.name}."
    assert (step["title"], step["status_look"]["label"]) == ("Start backup", "Waiting")
    assert page["has_steps"] is True and page["state"] == "running"
    row = Backup.objects.get(operation=second)
    text = api_as(boss).get(f"/api/v1/models/backup.backup/{row.pk}").data["text"]
    assert "has not started" in text and "running" not in text
    assert not [s for s in shown(boss, first)["steps"] if "Waiting" in s.get("note", "")]
    close(first, end(first, finished()))
    assert shown(boss, second)["steps"][0]["note"].startswith("Waiting")  # until it asks again
    start(second, ask(second), started(OTHER_RUN))
    (step,) = shown(boss, second)["steps"]
    assert "note" not in step


def test_who_does_not_see_servers_reads_no_name_of_one_nor_of_the_other_client(server, boss):
    first, second = take(boss, server.a), take(boss, server.b, "k2")
    start(first, begin(first)[0])
    ask(second)
    for role in ("operations", "functional_consultant"):
        user = make_user(role)
        grant(user, role, client=server.b.client)
        said = shown(user, second)
        if role == "operations":
            assert said["steps"][0]["note"] == "Waiting for another job on the server."
        for text in (server.on.name, "one.service", str(first.pk), server.a.name):
            assert text not in str(said["steps"])


# --- the memory ---------------------------------------------------------------------------------


def test_the_value_is_no_part_of_the_plan(server, boss, monkeypatch):
    """Changed in the middle of the night, it ends no operation: the next start has the new one."""
    operation = take(boss, server.a)
    assert effects(operation)[0]["args"].keys() == {"unit"}
    step = begin(operation)[0]
    monkeypatch.setattr(services, "JOB_MEMORY_MB", 700, raising=False)
    assert start(operation, step)["outcome"] == "succeeded"
    assert starts(operation)[0].args["memory_mb"] == 700


def test_two_gigabytes_is_what_a_job_gets(server, boss):
    whole(boss, server.a)
    assert starts(Operation.objects.get(action_type=KEY))[0].args["memory_mb"] == 2048


def test_too_little_memory_fails_with_the_reason_and_takes_no_older_backup(
    server, boss, monkeypatch
):
    whole(boss, server.a, finished(name=OLDER))
    monkeypatch.setattr(services, "JOB_MEMORY_MB", 256, raising=False)
    operation = take(boss, server.a, "k2")
    said = {**started(OTHER_RUN), "memory_mb": 256, "memory_limit_mb": 2048}
    start(operation, begin(operation)[0], said)
    assert starts(operation)[0].args["memory_mb"] == 256
    close(operation, end(operation, failed("memory_limit", OTHER_RUN)))
    older, row = Backup.objects.order_by("pk")
    assert (older.state, older.complete) == ("captured", True)
    assert (row.state, row.error) == ("failed", "memory_limit")
    text = api_as(boss).get(f"/api/v1/models/backup.backup/{row.pk}").data["text"]
    assert text.startswith("The backup needed more than 256 MB of memory")
    operation.refresh_from_db()
    assert operation.state == S.FAILED and not held(operation)


@pytest.mark.parametrize("mb", ["1,024", None, True, -5, 10**12])
def test_a_number_that_the_server_made_up_is_not_shown(server, boss, mb):
    operation = take(boss, server.a)
    start(operation, begin(operation)[0], {**started(), "memory_mb": mb})
    close(operation, end(operation, failed("memory_limit")))
    row = Backup.objects.get()
    text = api_as(boss).get(f"/api/v1/models/backup.backup/{row.pk}").data["text"]
    assert text == "The backup needed more memory than its job may use and was stopped."


# --- an older agent, an older helper ------------------------------------------------------------


@pytest.fixture
def older_agent(monkeypatch: Any) -> None:
    """While SHISO waits for a word, the agent takes the open start, but not one with the value."""

    def agent(seconds: float) -> None:
        for task in AgentTask.objects.filter(type="core.backup.start", state="pending"):
            if "memory_mb" in task.args:
                tell(task, "rejected", error="args_invalid")
            else:
                answer(task, started(OTHER_RUN))

    monkeypatch.setattr(activities, "time", SimpleNamespace(sleep=agent, monotonic=lambda: 0.0))
    quiet = {"is_cancelled": lambda: False, "is_worker_shutdown": lambda: False,
             "heartbeat": lambda *a: None}  # fmt: skip
    for name, value in quiet.items():
        monkeypatch.setattr(activity, name, value)


def run(operation: Operation, step: dict[str, Any]) -> dict[str, str]:
    given = {k: step[k] for k in ("step_id", "task_type", "args", "resource", "host_id")}
    return activities.run_agent_task(str(operation.pk), **given)


def test_an_older_agent_gets_the_same_start_once_without_the_value(server, boss, older_agent):
    whole(boss, server.a, failed("unsent_backup_waiting", backup=NAME))
    operation = take(boss, server.a, "k2")
    step = begin(operation)[0]
    assert step["args"]["remove"] == NAME
    assert run(operation, step)["outcome"] == "succeeded"
    by_step = {task.step_id: task for task in starts(operation)}
    refused, second = by_step["step-1.refused-1"], by_step["step-1"]
    assert second.args == step["args"]
    assert refused.args == {**step["args"], "memory_mb": 2048}
    assert second.fencing_generation == refused.fencing_generation
    assert run(operation, step)["outcome"] == "succeeded" and len(starts(operation)) == 2
    ordered = AuditEvent.objects.filter(action="backup.removal_ordered")
    assert ordered.filter(target_id=str(operation.pk)).count() == 1
    (shown_step,) = shown(boss, operation)["steps"]
    assert shown_step["note"].startswith(
        f"The agent on {server.on.name} is too old for this setting"
    )
    assert shown_step["status_look"]["label"] == "Succeeded"
    verdict = end(operation, finished(OTHER_RUN, OLDER))
    assert verdict["outcome"] == "succeeded"
    close(operation, verdict)
    row = Backup.objects.get(operation=operation)
    assert (row.state, row.run) == ("captured", OTHER_RUN)


def test_a_worker_that_stops_in_between_still_starts_once(server, boss, older_agent):
    operation = take(boss, server.a)
    step = begin(operation)[0]
    given = {k: step[k] for k in ("step_id", "task_type", "args", "resource", "host_id")}
    task = steps.ensure_task(operation, **given)
    tell(task, "rejected", error="args_invalid")
    assert steps.refused_memory(task)  # and here the worker stops
    assert run(operation, step)["outcome"] == "succeeded"
    assert ["memory_mb" in t.args for t in starts(operation)] in ([True, False], [False, True])


def test_another_refusal_is_the_end(server, boss, older_agent):
    operation = take(boss, server.a)
    step = begin(operation)[0]
    given = {k: step[k] for k in ("step_id", "task_type", "args", "resource", "host_id")}
    tell(steps.ensure_task(operation, **given), "rejected", error="unsupported_type")
    assert run(operation, step)["outcome"] == "failed" and len(starts(operation)) == 1


def test_an_older_helper_is_named_at_the_step(server, boss):
    operation = take(boss, server.a)
    start(operation, begin(operation)[0], {**started(), "memory_error": "helper_too_old"})
    (step,) = shown(boss, operation)["steps"]
    assert step["note"].startswith(f"The helper on {server.on.name} is too old for this setting")
