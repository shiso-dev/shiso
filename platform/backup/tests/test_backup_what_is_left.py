"""A run of the job deletes older backups on the server. So a backup reads "Complete" only while no
later run can have deleted it, whoever started that run and whether or not its end was heard."""

import threading
import time
from datetime import timedelta
from typing import Any

import pytest
from django.db import connection
from django.utils import timezone
from temporalio.exceptions import ApplicationError

from backup import services, texts
from backup.models import Backup
from base.audit.models import AuditEvent
from base.tests.authority_helpers import api_as
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import make_admin
from discovery.models import Resource
from fleet.agents import operation_recovery, steps
from fleet.agents.models import AgentTask
from fleet.operations import leases
from fleet.operations.models import Operation, ResourceFence, ResourceLease
from workflows import activities
from workflows.tests.long_job_helpers import OTHER_RUN, RUN, answer, started, tell
from workflows.tests.service_control_helpers import one_connection as one_connection

from .backup_helpers import (
    NAME,
    OLDER,
    begin,
    database,
    effects,
    end,
    failed,
    finished,
    looks,
    named,
    not_allowed,
    not_complete,
    odoo,
    second_database,
    start,
    take,
    whole,
)

pytestmark = pytest.mark.django_db
THIRD_RUN, FOURTH_RUN = "d" * 32, "e" * 32
FOREIGN = {"other_run": THIRD_RUN, "other_cursor": "s=1;i=20"}


@pytest.fixture
def env(world: Any, monkeypatch: Any) -> Any:
    monkeypatch.setattr(activities, "ANSWER_SECONDS", 0)
    odoo([world.envs["A1-prod"]])
    return world.envs["A1-prod"]


@pytest.fixture
def boss() -> Any:
    return make_admin()


def states() -> list[str]:
    return list(Backup.objects.order_by("pk").values_list("state", flat=True))


def close(boss: Any, operation: Operation) -> None:
    """An administrator closes the operation and says that the service is free again."""
    operation_recovery.fail_by_hand(boss, Operation.objects.get(pk=operation.pk), "looked at it")
    leases.expire_leases(timezone.now() + timedelta(days=1))
    for fence in ResourceFence.objects.filter(needs_reconciliation=True):
        leases.reconcile(boss, fence.resource, "looked at it")


def lost(boss: Any, env: Any, key: str = "k2", run: str = OTHER_RUN) -> Operation:
    """It started, and nobody heard of it again."""
    operation = take(boss, env, key)
    start(operation, begin(operation)[0], started(run))
    assert activities.watch_job(str(operation.pk), "step-1", True)["outcome"] == "needs_attention"
    return operation


def attention(boss: Any) -> int:
    rows = api_as(boss).get("/api/v1/attention").json()["results"]
    return len([row for row in rows if row["kind"] == "foreign_backup"])


def assert_unsure(boss: Any, row: Backup) -> None:
    said = api_as(boss).get(f"/api/v1/models/backup.backup/{row.pk}").json()
    assert said["state"] == "unsure"
    assert said["text"] == texts.UNSURE
    assert "complete" not in (said["text"] + said["state_label"]).lower()
    assert texts.ON_ITS_SERVER not in said["notes"]


# --- a later run of SHISO's own whose end is not known ----------------------------------------


def test_a_later_run_that_was_not_heard_of_again(env, boss):
    whole(boss, env)
    operation = lost(boss, env)
    assert_unsure(boss, Backup.objects.earliest("pk"))  # already while a person has to look
    close(boss, operation)
    assert Backup.objects.latest("pk").error == "no_end"
    assert_unsure(boss, Backup.objects.earliest("pk"))


def test_the_doubt_outlives_the_row_that_it_came_from(env, boss):
    whole(boss, env)
    close(boss, lost(boss, env))
    Backup.objects.filter(state="failed").delete()  # as `prune_expired_rows` after thirty days
    whole(boss, env, failed("table_locked", THIRD_RUN), "k3", THIRD_RUN)
    assert_unsure(boss, Backup.objects.earliest("pk"))


@pytest.mark.parametrize(
    "output",
    [finished(OTHER_RUN, "../x"), failed("ended_without_result", OTHER_RUN)],
    ids=["not readable", "no last word"],
)
def test_a_later_run_with_an_end_that_says_nothing(env, boss, output):
    whole(boss, env)
    whole(boss, env, output, "k2", OTHER_RUN)
    assert_unsure(boss, Backup.objects.earliest("pk"))


def test_a_start_that_was_interrupted_may_have_made_a_backup(env, boss):
    whole(boss, env)
    operation = take(boss, env, "k2")
    step = begin(operation)[0]
    start(operation, step, {"message": "the agent stopped"}, "interrupted", silent=True)
    assert_unsure(boss, Backup.objects.earliest("pk"))
    close(boss, operation)
    assert Backup.objects.latest("pk").error == "no_end"
    # and the run that came of it is SHISO's own
    answer(looks(operation, step)[0], finished(RUN, other_run=OTHER_RUN, other_cursor="s=1;i=2"))
    assert not AuditEvent.objects.filter(action="backup.not_started_by_shiso").exists()


def test_a_server_that_knows_of_later_operations_may_have_made_backups(env, boss):
    whole(boss, env)
    operation = take(boss, env, "k2")
    step = begin(operation)[0]
    given = {k: step[k] for k in ("step_id", "task_type", "args", "resource", "host_id")}
    tell(steps.ensure_task(operation, **given), "rejected", None, "stale_fence")
    verdict = activities.run_agent_task(str(operation.pk), **given)
    assert verdict["outcome"] == "needs_attention"
    assert_unsure(boss, Backup.objects.earliest("pk"))


def test_the_backup_of_a_lost_run_is_not_ordered_away_once_it_was_heard_of(env, boss):
    whole(boss, env, finished(RUN, OLDER))
    close(boss, lost(boss, env))
    third = take(boss, env, "k3")
    step = begin(third)[0]
    answer(looks(third, step)[0], finished(OTHER_RUN, **FOREIGN))
    start(third, step, started(FOURTH_RUN))
    verdict = end(third, failed("unsent_backup_waiting", FOURTH_RUN, backup=NAME))
    activities.finish(str(third.pk), verdict["outcome"], verdict["reason"])
    assert Backup.objects.get(name=NAME).state == "unsure"
    assert "remove" not in effects(take(boss, env, "k4"))[0]["args"]


def test_a_later_run_that_failed_for_a_known_reason_deletes_no_complete_one(env, boss):
    whole(boss, env)
    whole(boss, env, failed("storage_full", OTHER_RUN), "k2", OTHER_RUN)
    assert states() == ["captured", "failed"]


def test_one_that_is_not_complete_can_make_way_for_a_run_that_fails(env, boss):
    whole(boss, env, not_complete())
    whole(boss, env, failed("table_locked", OTHER_RUN), "k2", OTHER_RUN)
    assert states() == ["unsure", "failed"]


# --- the next look hears the end after all -----------------------------------------------------


def test_the_next_look_brings_the_end_that_was_lost(env, boss):
    whole(boss, env, finished(RUN, OLDER))
    close(boss, lost(boss, env))
    third = take(boss, env, "k3")
    (look,) = looks(third, begin(third)[0])
    assert look.args["invocation_id"] == OTHER_RUN
    answer(look, finished(OTHER_RUN))
    assert states() == ["expired", "captured", "running"]
    row = Backup.objects.get(state="captured")
    assert (row.name, row.error, row.expires_at, row.complete) == (NAME, "", None, True)


def test_an_end_that_is_heard_after_a_person_closed_the_operation(env, boss):
    whole(boss, env, finished(RUN, OLDER))
    operation = lost(boss, env)
    question = AgentTask.objects.get(operation=operation, step_id__startswith="step-1.ask-")
    close(boss, operation)
    assert states() == ["unsure", "failed"]
    answer(question, finished(OTHER_RUN))
    assert states() == ["expired", "captured"]


def test_a_lost_end_with_another_run_after_it_stays_in_doubt(env, boss):
    whole(boss, env, finished(RUN, OLDER))
    close(boss, lost(boss, env))
    third = take(boss, env, "k3")
    answer(looks(third, begin(third)[0])[0], finished(OTHER_RUN, **FOREIGN))
    assert states() == ["expired", "unsure", "running"]


def test_a_lost_failure_changes_nothing(env, boss):
    """Its waiting backup would change the plan of the operation that is on."""
    whole(boss, env, finished(RUN, OLDER))
    close(boss, lost(boss, env))
    third = take(boss, env, "k3")
    step = begin(third)[0]
    output = failed("unsent_backup_waiting", OTHER_RUN, backup=named("waiting2"))
    answer(looks(third, step)[0], output)
    assert states() == ["unsure", "failed", "running"]
    assert start(third, step, started(THIRD_RUN))["outcome"] == "succeeded"


# --- runs that SHISO did not start -------------------------------------------------------------


def test_a_run_by_hand_and_then_a_backup_that_failed(env, boss):
    whole(boss, env)
    operation = take(boss, env, "k2")
    step = begin(operation)[0]
    answer(looks(operation, step)[0], finished(**FOREIGN))
    start(operation, step, started(OTHER_RUN))
    assert_unsure(boss, Backup.objects.earliest("pk"))
    verdict = end(operation, failed("table_locked", OTHER_RUN))
    activities.finish(str(operation.pk), verdict["outcome"], verdict["reason"])
    assert states() == ["unsure", "failed"] and attention(boss) == 1


def test_a_run_by_hand_counts_also_when_the_start_was_never_sent(env, boss):
    whole(boss, env)
    operation = take(boss, env, "k2")
    answer(looks(operation, begin(operation)[0])[0], finished(**FOREIGN))
    activities.finish(str(operation.pk), "failed", "another operation held the service")
    assert states() == ["unsure", "failed"] and attention(boss) == 1


def test_a_run_by_hand_while_the_database_before_it_was_backed_up(env, boss):
    second_database(env)
    first = take(boss, env)
    one, two = begin(first)
    start(first, one)
    end(first, finished(RUN, named("firstaaa")))
    start(first, two, started(OTHER_RUN))
    verdict = end(first, finished(OTHER_RUN, named("secndaaa")), "step-2")
    activities.finish(str(first.pk), verdict["outcome"], verdict["reason"])
    second = take(boss, env, "k2")
    one, two = begin(second)
    start(second, one, started(THIRD_RUN))
    assert not AgentTask.objects.filter(operation=second, step_id__startswith="step-2").exists()
    end(second, finished(THIRD_RUN, named("firstbbb")))
    (look,) = looks(second, two)  # by hand in the meantime, on the second database
    answer(look, finished(OTHER_RUN, other_run="f" * 32, other_cursor="s=1;i=20"))
    start(second, two, started(FOURTH_RUN))
    verdict = end(second, failed("table_locked", FOURTH_RUN), "step-2")
    activities.finish(str(second.pk), verdict["outcome"], verdict["reason"])
    assert Backup.objects.get(name=named("secndaaa")).state == "unsure" and attention(boss) == 1


def test_a_run_by_hand_right_after_ours(env, boss):
    whole(boss, env, finished(**FOREIGN))
    assert_unsure(boss, Backup.objects.get())
    assert attention(boss) == 1


def test_a_run_by_hand_that_was_in_the_way(env, boss):
    whole(boss, env)
    operation = take(boss, env, "k2")
    verdict = start(operation, begin(operation)[0], started(THIRD_RUN, "already_running"))
    activities.finish(str(operation.pk), verdict["outcome"], verdict["reason"])
    assert states() == ["unsure", "failed"] and attention(boss) == 1
    # the next look goes on from there
    third = take(boss, env, "k3")
    assert looks(third, begin(third)[0])[0].args["invocation_id"] == THIRD_RUN


def test_each_run_by_hand_is_found_and_a_newer_complete_one_of_ours_ends_the_matter(env, boss):
    whole(boss, env)
    ours = RUN
    for day in range(1, 6):
        operation = take(boss, env, f"day-{day}")
        step = begin(operation)[0]
        (look,) = looks(operation, step)
        assert look.args["invocation_id"] == ours
        answer(look, finished(ours, other_run=f"{day}" * 32, other_cursor="s=1;i=2"))
        ours = f"{day + 10:x}" * 32
        start(operation, step, started(ours))
        assert attention(boss) == 1
        end(operation, finished(ours, named(f"day{day + 1}aaaa")))
        activities.finish(str(operation.pk), "succeeded", "")
        assert attention(boss) == 0
        assert states()[-1] == "captured"
    assert AuditEvent.objects.filter(action="backup.not_started_by_shiso").count() == 5


# --- the order on the server is the order of the starts --------------------------------------


def test_the_one_that_was_asked_for_first_ran_last(env, boss):
    one, two = take(boss, env, "k1"), take(boss, env, "k2")
    activities.begin_execution(str(one.pk), 0, 0)  # it has its row, and waits for the service
    step = begin(two)[0]
    with pytest.raises(ApplicationError):
        activities.run_action(str(one.pk))
    for operation, run, name in ((two, RUN, OLDER), (one, OTHER_RUN, NAME)):
        planned = step if operation is two else activities.run_action(str(one.pk))
        assert planned is not None
        start(operation, planned, started(run))
        assert end(operation, finished(run, name))["outcome"] == "succeeded"
        activities.finish(str(operation.pk), "succeeded", "")
    assert states() == ["captured", "expired"]


def heard_too_late(boss: Any, env: Any) -> Operation:
    """It ended well, but only after a person was asked to look."""
    operation = take(boss, env)
    start(operation, begin(operation)[0])
    activities.watch_job(str(operation.pk), "step-1", True)
    question = AgentTask.objects.get(operation=operation, step_id__contains=".ask-")
    answer(question, finished(RUN, OLDER))
    ResourceLease.objects.filter(operation=operation).update(expires_at=timezone.now())
    leases.expire_leases()
<<<<<<< refs/heads/bk2c
    # Not the turn on the server: that one is never flagged.
    held = ResourceLease.objects.exclude(resource__startswith=leases.TURN).get(operation=operation)
=======
    held = ResourceLease.objects.get(operation=operation, resource__startswith="service:")
>>>>>>> refs/remotes/public/development
    leases.reconcile(boss, held.resource, "it is free")
    return operation


def test_an_older_operation_that_is_closed_after_a_newer_backup(env, boss):
    older = heard_too_late(boss, env)
    whole(boss, env, finished(OTHER_RUN), "k2", OTHER_RUN)
    operation_recovery.fail_by_hand(boss, Operation.objects.get(pk=older.pk), "looked at it")
    assert states() == ["expired", "captured"]


def test_an_older_operation_that_is_closed_after_a_run_nobody_heard_of(env, boss):
    older = heard_too_late(boss, env)
    lost(boss, env)
    operation_recovery.fail_by_hand(boss, Operation.objects.get(pk=older.pk), "looked at it")
    assert states() == ["unsure", "running"]


def test_an_operation_that_is_closed_when_the_rows_of_later_runs_are_gone(env, boss):
    older = heard_too_late(boss, env)
    Backup.objects.update(started_at=timezone.now() - timedelta(days=31))
    operation_recovery.fail_by_hand(boss, Operation.objects.get(pk=older.pk), "looked at it")
    assert states() == ["unsure"]
    # a clean backup ends every doubt
    whole(boss, env, finished(FOURTH_RUN), "k2", FOURTH_RUN)
    assert states() == ["expired", "captured"]


# --- a question that was not answered ----------------------------------------------------------


@pytest.mark.parametrize(
    "said",
    [(None, "execution_error"), (finished(RUN, "../x", **FOREIGN), None), None],
    ids=["failed", "not readable", "no answer"],
)
def test_a_question_without_an_answer_does_not_mean_that_nobody_ran_it(env, boss, said):
    whole(boss, env)
    operation = take(boss, env, "k2")
    step = begin(operation)[0]
    (look,) = looks(operation, step)
    if said:
        answer(look, *said)
    start(operation, step, started(OTHER_RUN), silent=True)
    verdict = end(operation, failed("table_locked", OTHER_RUN))
    activities.finish(str(operation.pk), verdict["outcome"], verdict["reason"])
    assert_unsure(boss, Backup.objects.earliest("pk"))


def test_after_a_start_that_failed_the_same_question_is_asked_again(env, boss):
    whole(boss, env)
    operation = take(boss, env, "k2")
    step = begin(operation)[0]
    verdict = start(operation, step, not_allowed(), "execution_error", silent=True)
    activities.finish(str(operation.pk), verdict["outcome"], verdict["reason"])
    assert states() == ["captured", "failed"]
    third = take(boss, env, "k3")
    assert looks(third, begin(third)[0])[0].args["invocation_id"] == RUN


def test_a_database_that_was_away_for_a_moment(env, boss):
    whole(boss, env, finished(RUN, OLDER))
    db, operation = database(env), take(boss, env, "k2")
    Resource.objects.filter(pk=db.pk).update(state="proposed")
    activities.begin_execution(str(operation.pk), 0, 0)
    Resource.objects.filter(pk=db.pk).update(state="adopted")
    planned: Any = activities.run_action(str(operation.pk))
    start(operation, planned, started(OTHER_RUN))
    end(operation, finished(OTHER_RUN))
    activities.finish(str(operation.pk), "succeeded", "")
    assert states() == ["expired", "captured"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("first", ["older", "newer"])
def test_two_that_end_at_the_same_moment(env, boss, monkeypatch, first):
    """Two real transactions: each has written its row before the other commits."""
    older = heard_too_late(boss, env)
    newer = take(boss, env, "k2")
    start(newer, begin(newer)[0], started(OTHER_RUN))
    activities.watch_job(str(newer.pk), "step-1", False)
    answer(
        AgentTask.objects.get(operation=newer, step_id__startswith="step-1.ask-"),
        finished(OTHER_RUN),
    )
    written, me, errors, judge = threading.Barrier(2), threading.local(), [], services._judge

    def when_both_are_written(row: Backup) -> None:
        if not hasattr(me, "waited"):
            me.waited = True
            written.wait(20)
            if me.name != first:
                time.sleep(0.7)
        judge(row)
        if me.name == first:
            time.sleep(1.5)  # it has judged, and has not committed

    monkeypatch.setattr(services, "_judge", when_both_are_written)
    operation = Operation.objects.get(pk=older.pk)

    def run(name: str, what: Any) -> None:
        me.name = name
        try:
            what()
        except Exception as exc:
            errors.append(exc)
        finally:
            connection.close()

    jobs = {
        "older": lambda: operation_recovery.fail_by_hand(boss, operation, "looked at it"),
        "newer": lambda: activities.watch_job(str(newer.pk), "step-1", False),
    }
    threads = [threading.Thread(target=run, args=job) for job in jobs.items()]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(40)
    assert not errors and states() == ["expired", "captured"]


def test_a_lost_backup_that_was_ordered_away_does_not_come_back_as_complete(env, boss):
    whole(boss, env, finished(RUN, OLDER))
    operation = lost(boss, env)
    question = AgentTask.objects.get(operation=operation, step_id__startswith="step-1.ask-")
    close(boss, operation)
    whole(boss, env, failed("unsent_backup_waiting", THIRD_RUN, backup=NAME), "k3", THIRD_RUN)
    fourth = take(boss, env, "k4")
    assert effects(fourth)[0]["args"]["remove"] == NAME
    start(fourth, begin(fourth)[0], started(FOURTH_RUN))
    verdict = end(fourth, failed("table_locked", FOURTH_RUN))
    activities.finish(str(fourth.pk), verdict["outcome"], verdict["reason"])
    answer(question, finished(OTHER_RUN, NAME))
    assert_unsure(boss, Backup.objects.get(name=NAME))
