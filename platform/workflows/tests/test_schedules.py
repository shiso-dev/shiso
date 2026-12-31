"""M06-0 (b), decision 0170, AR51: every prune command runs as a Temporal Schedule, declared the
same way as the rescan and the lease sweep: a `schedules.py` in the module that owns the job. No
Temporal server: this compares the declarations with the commands and with the schedules the
worker would create."""

import re
from datetime import timedelta
from importlib import import_module
from pathlib import Path

from django.conf import settings
from temporalio.client import ScheduleActionStartWorkflow

from base import scheduling as schedules
from base.runner import worker

EVERY = {
    "shiso-lease-sweep": timedelta(minutes=1),
    "shiso-backup-storage-look": timedelta(days=1),
    "shiso-discovery-rescan": timedelta(minutes=1),
    "shiso-make-store-passwords": timedelta(minutes=5),
    "shiso-prune-idempotency-keys": timedelta(hours=1),
    "shiso-prune-server-errors": timedelta(days=1),
    "shiso-prune-rescans": timedelta(days=1),
    "shiso-prune-agent-nonces": timedelta(minutes=5),
    "shiso-prune-sessions": timedelta(days=1),
    "shiso-prune-audit-events": timedelta(days=1),
    "shiso-prune-operations": timedelta(days=1),
    "shiso-prune-task-outputs": timedelta(days=1),
    "shiso-prune-expired-rows": timedelta(days=1),
    "shiso-prune-drift-proposals": timedelta(days=1),
    "shiso-monitoring-partitions": timedelta(hours=1),
    "shiso-monitoring-database-size": timedelta(hours=1),
    "shiso-monitoring-evaluate": timedelta(seconds=60),
    "shiso-monitoring-prune-incidents": timedelta(days=1),
    "shiso-mail-prune-notifications": timedelta(days=1),
    "shiso-mail-prune-leftovers": timedelta(days=1),
    "shiso-monitoring-send-due": timedelta(seconds=60),
    "shiso-monitoring-heartbeat": timedelta(minutes=5),
    "shiso-monitoring-prune-deliveries": timedelta(days=1),
    "shiso-mail-send-queue": timedelta(seconds=60),
    "shiso-get-programs": timedelta(seconds=60),
    "shiso-send-backups": timedelta(seconds=60),
    "shiso-look-at-copies": timedelta(minutes=15),
    "shiso-prune-mail-queue": timedelta(days=1),
    "shiso-source-minute": timedelta(minutes=1),
    "shiso-source-prune-commits": timedelta(days=1),
}
# Jobs of an app whose command names carry the app's own prefix, not `prune_*`: listed here.
PREFIXED = {
    "monitoring_partitions": "monitoring",
    "mail_send_queue": "base",
    "backup_storage_look": "base",
    "make_store_passwords": "backup",
    "get_programs": "fleet",
    "send_backups": "backup",
    "look_at_copies": "backup",
    "monitoring_database_size": "monitoring",
    "monitoring_evaluate": "monitoring",
    "monitoring_prune_incidents": "monitoring",
    "mail_prune_notifications": "mail",
    "mail_prune_leftovers": "mail",
    "monitoring_send_due": "monitoring",
    "monitoring_heartbeat": "monitoring",
    "monitoring_prune_deliveries": "monitoring",
    "source_prune_commits": "source",
}


PRUNES = {
    "prune_idempotency_keys": "base",
    "prune_sessions": "base",
    "prune_expired_rows": "base",
    "prune_server_errors": "base",
    "prune_audit_events": "base",
    "prune_mail_queue": "base",
    "prune_rescans": "discovery",
    "prune_drift_proposals": "discovery",
    "prune_agent_nonces": "fleet",
    "prune_operations": "fleet",
    "prune_task_outputs": "fleet",
}


def test_every_prune_has_a_schedule_in_its_own_module():
    declared = {job.command: job.owner_module for job in schedules.prune_jobs()}
    assert declared == {**PRUNES, **PREFIXED}
    for job in schedules.prune_jobs():
        if job.command in PRUNES:  # `manage.py prune <command>` runs it, from its own module
            assert job.run.startswith(f"{job.owner_module}."), job.command


def test_the_listed_schedules_and_their_intervals_are_these():
    assert {job.id: job.every for job in schedules.declared()} == EVERY


def test_a_prune_schedule_is_not_declared_twice_and_ids_are_unique():
    ids = [job.id for job in schedules.declared()]
    assert len(ids) == len(set(ids))


def test_a_module_declares_its_schedules_in_one_file_and_nothing_else_creates_one():
    for module in settings.SHISO_MODULES:
        found = (Path(module.path) / "schedules.py").exists()
        if found:
            assert isinstance(import_module(f"{module.name}.schedules").SCHEDULES, list)
    worker_source = Path(worker.__file__).read_text(encoding="utf-8")
    assert len(re.findall(r"create_schedule\(", worker_source)) == 1  # one way (decision 0162)


def test_the_worker_builds_every_declared_schedule_the_same_way():
    built = {job.id: worker.build_schedule(job) for job in schedules.declared()}
    assert set(built) == set(EVERY)
    for job_id, schedule in built.items():
        assert isinstance(schedule.action, ScheduleActionStartWorkflow)
        assert schedule.spec.intervals[0].every == EVERY[job_id]


def test_a_prune_job_names_its_command_and_whether_it_needs_the_schema_owner():
    owner = {job.command: job.role != "runtime" for job in schedules.prune_jobs()}
    assert owner == {
        "prune_idempotency_keys": False,
        "backup_storage_look": False,
        "make_store_passwords": True,
        "get_programs": False,
        "send_backups": False,
        "look_at_copies": False,
        "mail_send_queue": False,
        "prune_mail_queue": False,
        "prune_server_errors": True,
        "prune_rescans": True,
        "prune_agent_nonces": False,
        "prune_sessions": False,
        "prune_audit_events": True,
        "prune_operations": True,
        "prune_task_outputs": True,
        "prune_expired_rows": False,
        "prune_drift_proposals": False,
        "monitoring_partitions": True,
        "monitoring_database_size": False,
        "monitoring_evaluate": False,
        "monitoring_prune_incidents": False,
        "mail_prune_notifications": False,
        "mail_prune_leftovers": False,
        "monitoring_send_due": False,
        "monitoring_heartbeat": False,
        "monitoring_prune_deliveries": True,
        "source_prune_commits": False,
    }
