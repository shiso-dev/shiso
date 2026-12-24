"""What a person reads about a backup that did not go well, and what SHISO writes in the history."""

from datetime import timedelta
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from temporalio.exceptions import ApplicationError

from backup import texts
from backup.models import Backup
from base.accounts.models import Grant
from base.audit.models import AuditEvent
from base.tests.authority_helpers import api_as, grant, make_user
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import make_admin
from fleet.agents.models import Agent, AgentTask
from fleet.operations.models import Operation
from workflows import activities
from workflows.tests.long_job_helpers import OTHER_RUN, RUN, started
from workflows.tests.service_control_helpers import one_connection as one_connection

from .backup_helpers import (
    OLDER,
    begin,
    effects,
    end,
    failed,
    finished,
    not_allowed,
    not_complete,
    odoo,
    second_database,
    start,
    take,
    whole,
)

pytestmark = pytest.mark.django_db
BACKUPS = "/api/v1/models/backup.backup/"


@pytest.fixture
def env(world: Any, monkeypatch: Any) -> Any:
    monkeypatch.setattr(activities, "ANSWER_SECONDS", 0)
    odoo([world.envs["A1-prod"]])
    return world.envs["A1-prod"]


@pytest.fixture
def boss() -> Any:
    return make_admin()


def refused(boss: Any, env: Any, output: Any, key: str = "k") -> dict[str, Any]:
    """The backup, read by API, after a start that failed with this answer."""
    operation = take(boss, env, key)
    verdict = start(operation, begin(operation)[0], output, "execution_error")
    activities.finish(str(operation.pk), verdict["outcome"], verdict["reason"])
    said: dict[str, Any] = api_as(boss).get(f"{BACKUPS}{Backup.objects.latest('pk').pk}").json()
    return said


# --- why it did not start --------------------------------------------------------------------


@pytest.mark.parametrize("word", ["job_not_allowed", "template_outdated", "bad_arguments"])
def test_the_agent_says_in_one_word_that_an_administrator_has_to_allow_it(env, boss, word):
    said = refused(boss, env, not_allowed(word))
    assert said["error"] == word
    assert said["command"].startswith("sudo shiso-agent job allow backup ")
    assert said["text"] == f"{texts.ERRORS[word]} {texts.COMMAND_BELOW}"


def test_without_a_command_nothing_points_at_one(env, boss):
    refused(boss, env, not_allowed())
    (row,) = api_as(boss).get(BACKUPS).json()["results"]
    assert "command" not in row and row["text"] == texts.ERRORS["job_not_allowed"]
    Backup.objects.update(database=None)
    said = api_as(boss).get(f"{BACKUPS}{row['id']}").json()
    assert said["command"] == "" and "command" not in said["text"].lower()


@pytest.mark.parametrize("word", [None, 7, ["job_not_allowed"], "please_call_me", "x" * 5000])
def test_an_agent_without_the_word_still_gives_a_result_one_can_read(env, boss, word):
    said = refused(boss, env, not_allowed() | {"error": word})
    assert (said["error"], said["command"]) == ("not_started", "")
    for reason in ("offline", "another operation", "not allow", "right"):
        assert reason in said["text"]


# --- one of several ---------------------------------------------------------------------------


def test_the_second_database_after_one_that_is_not_complete(env, boss):
    second_database(env)
    operation = take(boss, env)
    start(operation, begin(operation)[0])
    verdict = end(operation, not_complete())
    activities.finish(str(operation.pk), verdict["outcome"], verdict["reason"])
    second, first = api_as(boss).get(BACKUPS).json()["results"]
    assert first["text"] == texts.NOT_COMPLETE and second["error"] == "not_run"
    assert "failed" not in second["text"] and "stopped" in second["text"]


def test_while_a_person_has_to_look_nothing_reads_as_running(env, boss):
    second_database(env)
    operation = take(boss, env)
    start(operation, begin(operation)[0])
    activities.watch_job(str(operation.pk), "step-1", True)
    second, first = api_as(boss).get(BACKUPS).json()["results"]
    assert (second["state"], second["error"]) == ("failed", "not_run")
    assert first["text"] == texts.UNHEARD != texts.RUNNING


def test_the_list_asks_the_database_as_often_for_ten_as_for_one(env, boss):
    refused(boss, env, not_allowed())
    api, row, counts = api_as(boss), Backup.objects.get(), []
    for rows in (1, 10):
        while Backup.objects.count() < rows:
            row.pk = row.operation = None
            row.save()
        api.get(BACKUPS)
        with CaptureQueriesContext(connection) as asked:
            assert api.get(BACKUPS).json()["count"] == rows
        counts.append(len(asked))
    assert counts[0] == counts[1]


# --- a waiting backup that is ordered away --------------------------------------------------


def test_a_waiting_backup_is_not_forgotten_after_a_start_that_failed(env, boss):
    whole(boss, env, failed("unsent_backup_waiting", backup=OLDER))
    operation = take(boss, env, "k2")
    begin(operation)
    activities.finish(str(operation.pk), "failed", "the agent never asked for the task")
    assert effects(take(boss, env, "k3"))[0]["args"]["remove"] == OLDER


def test_the_history_says_ordered_away_only_when_the_order_was_given(env, world, boss):
    whole(boss, env, failed("unsent_backup_waiting", backup=OLDER))
    user = make_user("ops")
    grant(user, "operations", client=world.a)
    operation = take(user, env, "k2")
    step = begin(operation)[0]
    Grant.objects.filter(user=user).delete()
    given = {k: step[k] for k in ("step_id", "task_type", "args", "resource", "host_id")}
    with pytest.raises(ApplicationError):
        activities.run_agent_task(str(operation.pk), **given)
    ordered = AuditEvent.objects.filter(action="backup.removal_ordered")
    assert not ordered.exists()
    activities.finish(str(operation.pk), "failed", "no right")
    third = take(boss, env, "k3")
    start(third, begin(third)[0], started(OTHER_RUN))
    assert ordered.get().target_id == str(third.pk)


# --- a time that cannot be ---------------------------------------------------------------------


@pytest.mark.parametrize("name", ["99991231T235959Z-abcdefgh", "00010101T000000Z-abcdefgh"])
def test_a_time_that_cannot_be_is_no_backup(env, boss, name):
    operation = take(boss, env)
    start(operation, begin(operation)[0])
    with pytest.raises(ApplicationError) as stopped:
        end(operation, finished(RUN, name))
    activities.finish(str(operation.pk), "unsure", str(stopped.value))
    assert (Backup.objects.get().error, Backup.objects.get().name) == ("answer_not_readable", "")
    assert Operation.objects.get(pk=operation.pk).state == "needs_attention"


def test_the_clock_of_a_server_may_be_some_hours_wrong(env, boss):
    late = timezone.now() + timedelta(hours=20)
    whole(boss, env, finished(RUN, f"{late:%Y%m%dT%H%M%SZ}-abcdefgh"))
    assert Backup.objects.get().state == "captured"


@pytest.mark.parametrize("hours", [-25, 25])
def test_no_backup_starts_while_the_clock_of_the_server_is_a_day_off(env, boss, hours):
    whole(boss, env)
    operation = take(boss, env, "k2")
    Agent.objects.update(clock_skew_ms=hours * 3_600_000)
    with pytest.raises(ValidationError, match="clock"):
        take(boss, env, "k3")
    # it was right when the backup was asked for
    with pytest.raises(ApplicationError):
        begin(operation)
    activities.finish(str(operation.pk), "failed", "the plan changed")
    assert not AgentTask.objects.filter(operation=operation).exists()
    second, first = api_as(boss).get(BACKUPS).json()["results"]
    assert second["text"] == texts.CLOCK and first["state"] == "captured"
    Agent.objects.update(clock_skew_ms=hours * 3_000_000)  # some hours are no harm
    take(boss, env, "k4")


def test_while_a_backup_runs_its_text_says_what_happens_to_the_older_one(env, boss):
    whole(boss, env)
    operation = take(boss, env, "k2")
    start(operation, begin(operation)[0], started(OTHER_RUN))
    assert "older" in api_as(boss).get(BACKUPS).json()["results"][0]["text"]
