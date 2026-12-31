"""A scheduled command that is no prune (alerts, their messages, the heartbeat, the database size,
the sample partitions) does not hang on the prunes' switch, and its failure is not called one."""

import subprocess
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from django.core.management import call_command

from base import scheduling
from base.audit.models import AuditEvent
from base.runner import prune_activities
from monitoring import partitions

NO_PRUNE = {
    "backup_storage_look",
    "get_programs",
    "mail_send_queue",
    "make_store_passwords",
    "send_backups",
    "look_at_copies",
    "monitoring_evaluate",
    "monitoring_send_due",
    "monitoring_heartbeat",
    "monitoring_database_size",
    "monitoring_partitions",
}
COMMANDS = {job.command for job in scheduling.prune_jobs()}
PRUNES = COMMANDS - NO_PRUNE


def enabled() -> set[str]:
    return {job.command for job in scheduling.declared() if job.command and job.enabled}


@pytest.mark.parametrize(
    ("prunes", "commands", "expected"),
    [
        (True, True, COMMANDS),
        (False, True, NO_PRUNE),
        (True, False, PRUNES),
        (False, False, set()),
    ],
)
def test_each_switch_stops_only_its_own_jobs(settings, prunes, commands, expected):
    settings.SHISO_PRUNE_SCHEDULES = prunes
    settings.SHISO_COMMAND_SCHEDULES = commands
    assert enabled() == expected


def test_both_kinds_run_the_same_way():
    plain = scheduling.command_job("example_job", timedelta(hours=1), role="prune")
    prune = scheduling.prune("example_job", timedelta(hours=1), role="prune")
    for name in ("id", "every", "workflow", "args", "timeout", "catchup", "command", "role"):
        assert getattr(plain, name) == getattr(prune, name), name


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("command", "action"),
    [
        ("monitoring_evaluate", "schedule.command_failed"),
        ("prune_sessions", "retention.prune_failed"),
        ("a_job_that_was_removed", "schedule.command_failed"),
    ],
)
def test_a_failed_job_is_audited_as_what_it_is(monkeypatch, command, action):
    failed = SimpleNamespace(returncode=1, stdout="", stderr="boom")
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: failed)
    with pytest.raises(Exception, match="boom|no loaded module declares"):
        prune_activities.run_prune(command, False)
    event = AuditEvent.objects.get(detail__command=command)
    assert (event.action, event.outcome) == (action, AuditEvent.Outcome.FAILED)


@pytest.mark.django_db
@pytest.mark.parametrize("prunes", [True, False])
def test_partitions_are_always_made_and_dropped_only_with_the_prunes(
    settings, monkeypatch, capsys, prunes
):
    settings.SHISO_PRUNE_SCHEDULES = prunes
    monkeypatch.setattr(partitions, "drop_old", lambda now, result, dry: result.say("drop_old"))
    later = datetime.now(UTC) + timedelta(days=400)
    call_command("monitoring_partitions", now=later.isoformat(), dry_run=True)
    said = capsys.readouterr().out.splitlines()
    assert f"would create {partitions.RAW}_p{later:%Y%m%d}" in said
    assert ("drop_old" in said) is prunes
    assert ("old partitions are kept: SHISO_PRUNE_SCHEDULES is off" in said) is not prunes
