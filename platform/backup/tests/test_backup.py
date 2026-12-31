"""A backup by API: what is planned, whose answers count, what is stored, and what SHISO says."""

import re
from datetime import timedelta
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.utils import timezone
from temporalio.exceptions import ApplicationError

from backup import texts
from backup.models import Backup
from base.audit.models import AuditEvent
from base.tests.authority_helpers import api_as
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import make_admin
from discovery.models import Relation, Resource
from fleet.agents.models import Agent, AgentTask, AgentTaskResult
from fleet.operations import decisions
from fleet.operations.actions import ACTIONS
from fleet.operations.models import Operation, PlanRevision, ResourceLease
from workflows import activities
from workflows.tests.long_job_helpers import OTHER_RUN, RUN, answer, started
from workflows.tests.service_control_helpers import one_connection as one_connection

from .backup_helpers import (
    KEY,
    NAME,
    NOON,
    OLDER,
    SHA,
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
)  # fmt: skip

pytestmark = pytest.mark.django_db
S = Backup.State
THIRD_RUN = "d" * 32


@pytest.fixture
def env(world: Any, monkeypatch: Any) -> Any:
    monkeypatch.setattr(activities, "ANSWER_SECONDS", 0)
    odoo([world.envs["A1-prod"]])
    return world.envs["A1-prod"]


@pytest.fixture
def boss() -> Any:
    return make_admin()


def shown(boss: Any) -> dict[str, Any]:
    row = Backup.objects.latest("pk")
    said: dict[str, Any] = api_as(boss).get(f"/api/v1/models/backup.backup/{row.pk}").data
    return said


# --- the plan -------------------------------------------------------------------------------


def test_the_operation_starts_the_job_of_this_database_and_watches_it(env, boss):
    db, operation = database(env), take(boss, env)
    (effect,) = effects(operation)
    assert effect["args"] == {"unit": f"shiso-job-backup-e{env.pk}-d{db.pk}.service"}
    assert effect["resource"] == f"service:{db.host_id}.odoo.service"
    watch = effect["watch"]
    assert watch["task_type"] == "core.backup.status" and watch["gap_seconds"] == 300
    assert watch["longest_seconds"] == 6 * 3600 + 5 * 60 + 60 + 5 * 60
    assert operation.state == Operation.State.QUEUED  # nobody approves a backup
    assert ACTIONS[KEY].cancel_task == "core.backup.cancel"


def test_the_service_is_held_until_the_end(env, boss):
    operation = take(boss, env)
    start(operation, begin(operation)[0])
    held = ResourceLease.objects.filter(operation=operation)
    lease = held.get(resource__startswith="service:")
    assert lease.expires_at > timezone.now() + timedelta(hours=6)


@pytest.mark.parametrize(
    "arguments", [{"remove": NAME}, {"unit": "ssh.service"}, {"database": 1}, [], None, "x"]
)
def test_the_api_takes_no_arguments_so_nobody_orders_a_backup_away(env, boss, arguments):
    with pytest.raises(ValidationError):
        ACTIONS[KEY].validate(arguments)


def test_refused_without_a_database_a_service_or_systemd(world, boss):
    env = world.envs["A1-stg"]
    with pytest.raises(ValidationError, match="no adopted database"):
        take(boss, env)
    runtime = odoo([env])
    Resource.objects.filter(pk=runtime.pk).update(flavor="compose")
    with pytest.raises(ValidationError, match="systemd"):
        take(boss, env)
    Relation.objects.filter(kind="serves").delete()
    with pytest.raises(ValidationError, match="Odoo service"):
        take(boss, env)


@pytest.mark.parametrize("name", ["acme; reboot", "$(id)", "acme b", "-x", "a\nb", "é", "x" * 64])
def test_a_name_that_is_no_name_never_gets_into_a_command(env, boss, name):
    Resource.objects.filter(kind="database").update(name=name)
    with pytest.raises(ValidationError) as refused:
        take(boss, env)
    assert name not in str(refused.value)


# --- what is stored ---------------------------------------------------------------------------


def test_a_complete_backup(env, boss):
    operation = whole(boss, env)
    assert operation.state == Operation.State.SUCCEEDED
    row = Backup.objects.get()
    assert (row.state, row.complete, row.name, row.manifest_sha256) == (S.CAPTURED, True, NAME, SHA)
    assert (row.files, row.bytes, row.missing, row.damaged, row.left_out) == (3, 2048, 0, 0, 0)
    assert row.data_as_of == NOON
    assert (row.odoo_version, row.release) == ("17.0", "/opt/odoo/addons")
    assert (row.environment_name, row.client_name) == (env.name, env.client.name)
    said = shown(boss)
    assert "not yet test-restored" in said["text"] and texts.NOT_CHECKED in said["notes"]
    for word in ("restorable", "verified", "checked"):
        assert word not in said["text"].lower()


def test_a_backup_that_is_not_complete_keeps_its_numbers(env, boss):
    whole(boss, env, not_complete(missing=2, left_out=1))
    row = Backup.objects.get()
    assert (row.state, row.complete, row.missing, row.left_out) == (S.CAPTURED, False, 2, 1)
    said = shown(boss)
    assert "Not complete" in said["text"] and texts.LEFT_OUT in said["notes"]


def test_the_start_is_running_and_every_failure_has_words(env, boss):
    operation = take(boss, env)
    step = begin(operation)[0]
    assert Backup.objects.get().state == S.RUNNING
    start(operation, step)
    verdict = end(operation, failed("table_locked"))
    activities.finish(str(operation.pk), verdict["outcome"], verdict["reason"])
    row = Backup.objects.get()
    assert (row.state, row.error, row.complete) == (S.FAILED, "table_locked", None)
    assert shown(boss)["text"] == texts.ERRORS["table_locked"]


def test_two_databases_are_two_backups_one_after_the_other(env, boss):
    whole(boss, env, failed("unsent_backup_waiting", backup=OLDER))
    second_database(env)
    operation = take(boss, env, "k2")
    first, second = begin(operation)
    runs = iter((OTHER_RUN, THIRD_RUN))
    for step, name in ((first, NAME), (second, named("second22"))):
        run = next(runs)
        assert start(operation, step, started(run))["outcome"] == "succeeded"
        assert end(operation, finished(run, name), step["step_id"])["outcome"] == "succeeded"
    activities.finish(str(operation.pk), "succeeded", "")
    operation.refresh_from_db()
    assert operation.state == Operation.State.SUCCEEDED
    assert Backup.objects.filter(operation=operation, state=S.CAPTURED).count() == 2


def test_a_newer_backup_takes_the_place_of_the_older_one_as_on_the_server(env, boss):
    whole(boss, env, finished(RUN, OLDER))
    whole(boss, env, not_complete(OTHER_RUN), "k2", OTHER_RUN)
    states = list(Backup.objects.order_by("pk").values_list("state", flat=True))
    assert states == [S.CAPTURED, S.CAPTURED]  # one that is not complete replaces no complete one
    whole(boss, env, finished(THIRD_RUN), "k3", THIRD_RUN)
    states = list(Backup.objects.order_by("pk").values_list("state", flat=True))
    assert states == [S.EXPIRED, S.EXPIRED, S.CAPTURED]


# --- the answers of the server are checked again ------------------------------------------------

BAD: dict[str, dict[str, Any]] = {
    "no complete": {"complete": None},
    "complete is a word": {"complete": "true"},
    "complete is a number": {"complete": 1},
    "complete with missing files": {"missing": 1},
    "complete with damaged files": {"damaged": 1},
    "complete without a table": {"left_out": 1},
    "a path": {"backup": "../../etc"},
    "a name with a line end": {"backup": NAME + "\n"},
    "the name of one that is not complete": {"backup": NAME + ".not-complete"},
    "a day that does not exist": {"backup": "20261399T020000Z-abcdefgh"},
    "no name": {"backup": None},
    "a hash with a line end": {"manifest_sha256": SHA + "\n"},
    "a short hash": {"manifest_sha256": "c" * 63},
    "a negative number": {"files": -1},
    "a number too large": {"bytes": 2**63},
    "a number that is a truth": {"files": True},
    "a number with a point": {"files": 1.5},
    "a text for a number": {"files": "<b>3</b>"},
}


@pytest.mark.parametrize("why", BAD)
def test_an_end_that_cannot_be_is_no_backup(env, boss, why):
    output = {k: v for k, v in finished(**BAD[why]).items() if v is not None}
    operation = take(boss, env)
    start(operation, begin(operation)[0])
    said = end(operation, output)
    assert said["outcome"] == "failed"
    assert activities.finish(str(operation.pk), said["outcome"], said["reason"]) == "failed"
    row = Backup.objects.get()
    assert (row.state, row.error, row.name) == (S.FAILED, "answer_not_readable", "")
    kept = {"state", "invocation_id", "cursor", "error"}
    stored = AgentTaskResult.objects.get(
        task__step_id__contains=".ask-", output__isnull=False
    ).output
    operation.refresh_from_db()
    assert stored and operation.result
    assert set(stored) == set(operation.result["output"]) == kept


def test_a_name_that_shiso_knows_is_no_new_backup(env, boss):
    whole(boss, env)
    operation = take(boss, env, "k2")
    start(operation, begin(operation)[0], started(OTHER_RUN))
    with pytest.raises(ApplicationError) as stopped:  # what the workflow answers with "unsure"
        end(operation, finished(OTHER_RUN, NAME))
    assert activities.finish(str(operation.pk), "unsure", str(stopped.value)) == "needs_attention"
    assert Backup.objects.filter(name=NAME).count() == 1


def test_a_good_end_counts_also_when_the_operation_broke_before_it_was_written(env, boss):
    operation = take(boss, env)
    start(operation, begin(operation)[0])
    activities.watch_job(str(operation.pk), "step-1", False)
    answer(AgentTask.objects.get(step_id__contains=".ask-"), finished())
    assert activities.finish(str(operation.pk), "unsure", "the worker broke") == "needs_attention"
    assert (Backup.objects.get().state, Backup.objects.get().name) == (S.CAPTURED, NAME)


@pytest.mark.django_db(transaction=True)
def test_every_step_locks_inside_a_transaction_of_its_own(env, boss):
    """The other tests run inside one, which would hide a lock that has none."""
    assert whole(boss, env).state == Operation.State.SUCCEEDED
    assert Backup.objects.get().state == S.CAPTURED


def test_the_texts_of_the_server_are_not_stored(env, boss):
    operation = take(boss, env)
    start(operation, begin(operation)[0])
    output = failed("your_password_is_wrong", backup="<script>", note="call me", phase="hello")
    verdict = end(operation, output)
    activities.finish(str(operation.pk), verdict["outcome"], verdict["reason"])
    row = Backup.objects.get()
    assert (row.state, row.error, row.unsent) == (S.FAILED, "unknown", "")
    operation.refresh_from_db()
    kept = str([operation.result, *AgentTaskResult.objects.values_list("output", flat=True)])
    assert not any(word in kept for word in ("password", "script", "call me", "hello"))
    assert shown(boss)["text"] == texts.ERRORS["unknown"]


@pytest.mark.parametrize(
    "fields",
    [
        {"complete": None},
        {"missing": 1},
        {"complete": False},
        {"name": ""},
        {"manifest_sha256": ""},
        {"received_at": None},
        {"started_at": None},
        {"state": S.FAILED},
    ],
)
def test_the_database_refuses_a_backup_that_does_not_say_what_it_is(env, boss, fields):
    whole(boss, env)
    with pytest.raises(IntegrityError), transaction.atomic():
        Backup.objects.update(**fields)


# --- the server's administrator has not said yes -------------------------------------------------


def test_the_exact_command_when_the_server_does_not_allow_it_yet(env, boss):
    operation = take(boss, env)
    verdict = start(operation, begin(operation)[0], not_allowed(), "execution_error")
    activities.finish(str(operation.pk), verdict["outcome"], verdict["reason"])
    said, db = shown(boss), database(env)
    assert said["state"] == "failed" and said["error"] == "job_not_allowed"
    name = f"e{env.pk}-d{db.pk}"
    assert said["command"] == (
        f"sudo shiso-agent job allow backup --name {name} --environment {env.pk} "
        f"--unit odoo.service --database {db.name} --folder /var/backups/shiso/{name}"
    )
    assert re.fullmatch(r"[A-Za-z0-9 ._/-]+", said["command"])


def test_no_command_where_none_is_needed(env, boss):
    whole(boss, env)
    assert shown(boss)["command"] == ""


def test_an_agent_that_never_asked(env, boss):
    operation = take(boss, env)
    begin(operation)
    activities.finish(str(operation.pk), "failed", "expired")
    row = Backup.objects.get()
    assert (row.state, row.error) == (S.FAILED, "not_started")


def test_a_cancel(env, boss):
    operation = take(boss, env)
    start(operation, begin(operation)[0])
    decisions.cancel(boss, operation, "it slows Odoo down")
    verdict = end(operation, failed("cancelled"))
    assert verdict["outcome"] == "canceled"
    activities.finish(str(operation.pk), "canceled", "")
    assert Backup.objects.get().error == "cancelled"


# --- a backup that SHISO does not know ------------------------------------------------------------


def test_a_waiting_backup_that_nobody_knows_is_ordered_away_with_a_history(env, boss):
    whole(boss, env, failed("unsent_backup_waiting", backup=OLDER))
    operation = take(boss, env, "k2")
    assert effects(operation)[0]["args"]["remove"] == OLDER
    start(operation, begin(operation)[0], started(OTHER_RUN))
    event = AuditEvent.objects.get(action="backup.removal_ordered")
    assert event.target_id == str(operation.pk) and event.client_id == env.client_id
    assert OLDER in str(event.detail)


@pytest.mark.parametrize("known", [S.CAPTURED, S.EXPIRED])
def test_one_that_shiso_knows_is_never_ordered_away(env, boss, known):
    whole(boss, env, finished(RUN, OLDER))
    if known == S.EXPIRED:
        Backup.objects.update(state=known, expires_at=timezone.now())
    whole(boss, env, failed("unsent_backup_waiting", OTHER_RUN, backup=OLDER), "k2", OTHER_RUN)
    assert "remove" not in effects(take(boss, env, "k3"))[0]["args"]
    assert not AuditEvent.objects.filter(action="backup.removal_ordered").exists()


@pytest.mark.parametrize("name", ["../x", "a/b", OLDER + ".not-complete", OLDER + "\n", 7, ""])
def test_only_the_name_of_a_complete_backup_is_remembered(env, boss, name):
    whole(boss, env, failed("unsent_backup_waiting", backup=name))
    assert Backup.objects.get().unsent == ""
    assert "remove" not in effects(take(boss, env, "k2"))[0]["args"]


# --- a run that SHISO did not start ---------------------------------------------------------


def attention(user: Any) -> list[dict[str, Any]]:
    rows = api_as(user).get("/api/v1/attention").json()["results"]
    return [r for r in rows if r["kind"] == "foreign_backup"]


def test_the_next_start_looks_for_a_run_in_between(env, boss):
    whole(boss, env)
    operation = take(boss, env, "k2")
    step = begin(operation)[0]
    (look,) = looks(operation, step)
    assert look.type == "core.backup.status" and look.args["invocation_id"] == RUN
    assert not attention(boss)
    answer(look, finished(other_run=THIRD_RUN, other_cursor="s=1;i=20"))
    start(operation, step, started(OTHER_RUN))
    event = AuditEvent.objects.get(action="backup.not_started_by_shiso")
    assert event.client_id == env.client_id
    assert len(attention(boss)) == 1
    steps = api_as(boss).get(f"/api/v1/models/operations.operation/{operation.pk}").data["steps"]
    assert [s["type"] for s in steps] == ["core.backup.start"]  # the question is no step
    end(operation, finished(OTHER_RUN, named("ours2222")))
    activities.finish(str(operation.pk), "succeeded", "")
    assert not attention(boss)  # a clean backup of our own ends the matter
    # the next look goes on from our own run, which came after the one that was found
    third = take(boss, env, "k3")
    step = begin(third)[0]
    (look,) = looks(third, step)
    assert look.args["invocation_id"] == OTHER_RUN
    answer(look, finished(OTHER_RUN, named("ours2222")))
    start(third, step, started("e" * 32))
    end(third, finished("e" * 32, named("clean222")))
    assert AuditEvent.objects.filter(action="backup.not_started_by_shiso").count() == 1
    assert not attention(boss)


def test_our_own_new_run_is_no_stranger(env, boss):
    whole(boss, env)
    operation = take(boss, env, "k2")
    step = begin(operation)[0]
    # the question is answered after our job began, and before its start is
    answer(looks(operation, step)[0], finished(other_run=OTHER_RUN, other_cursor="s=1;i=20"))
    start(operation, step, started(OTHER_RUN))
    assert not attention(boss)


def test_the_first_backup_and_an_agent_that_is_gone_have_nothing_to_look_for(env, boss):
    operation = take(boss, env)
    assert not looks(operation, begin(operation)[0])
    activities.finish(str(operation.pk), "failed", "")
    whole(boss, env, key="k2")
    Agent.objects.update(revoked_at=timezone.now())
    operation = take(boss, env, "k3")
    with pytest.raises(ValidationError):
        looks(operation, begin(operation)[0])


def test_a_run_that_is_on_when_ours_should_start(env, boss):
    operation = take(boss, env)
    verdict = start(operation, begin(operation)[0], started(OTHER_RUN, "already_running"))
    assert verdict["outcome"] == "failed"
    activities.finish(str(operation.pk), "failed", verdict["reason"])
    assert Backup.objects.get().error == "other_run_on"
    assert len(attention(boss)) == 1


# --- how long a row stays -------------------------------------------------------------------


def test_rows_with_nothing_behind_them_go_after_thirty_days(env, boss):
    whole(boss, env, failed("storage_full"))
    whole(boss, env, finished(OTHER_RUN), "k2", OTHER_RUN)
    assert Backup.objects.get(state=S.CAPTURED).expires_at is None
    old = Backup.objects.get(state=S.FAILED)
    for days, left in ((29, 2), (31, 1)):
        Backup.objects.filter(pk=old.pk).update(expires_at=timezone.now() - timedelta(days=days))
        call_command("prune", "prune_expired_rows")
        assert Backup.objects.count() == left


def test_a_backup_outlives_its_operation(env, boss):
    operation = whole(boss, env)
    before = Backup.objects.values().get()
    old = timezone.now() - timedelta(days=500)
    Operation.objects.filter(pk=operation.pk).update(created_at=old, updated_at=old)
    PlanRevision.objects.update(created_at=old)
    AgentTaskResult.objects.update(received_at=old)
    call_command("prune", "prune_operations")
    assert not Operation.objects.filter(pk=operation.pk).exists()
    assert Backup.objects.values().get() == before | {"operation_id": None}
    assert shown(boss)["state"] == S.CAPTURED
