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
from workflows import worker

EVERY = {
    "shiso-lease-sweep": timedelta(minutes=1),
    "shiso-discovery-rescan": timedelta(minutes=1),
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
    "shiso-monitoring-send-due": timedelta(seconds=60),
    "shiso-monitoring-heartbeat": timedelta(minutes=5),
    "shiso-monitoring-prune-deliveries": timedelta(days=1),
}
# Monitoring's jobs are commands too (M06-2): their names are not `prune_*`, so they are listed.
MONITORING = {
    "monitoring_partitions": "monitoring",
    "monitoring_database_size": "monitoring",
    "monitoring_evaluate": "monitoring",
    "monitoring_prune_incidents": "monitoring",
    "monitoring_send_due": "monitoring",
    "monitoring_heartbeat": "monitoring",
    "monitoring_prune_deliveries": "monitoring",
}


def prune_commands() -> dict[str, str]:
    """Each `prune_*` management command of a loaded module, with the module that owns it."""
    found: dict[str, str] = {}
    for module in settings.SHISO_MODULES:
        for path in Path(module.path).glob("**/management/commands/prune_*.py"):
            found[path.stem] = module.name
    return found


def test_every_prune_command_has_a_schedule_in_its_own_module():
    commands = prune_commands()
    assert set(commands) == {
        "prune_idempotency_keys",
        "prune_server_errors",
        "prune_rescans",
        "prune_agent_nonces",
        "prune_sessions",
        "prune_audit_events",
        "prune_operations",
        "prune_task_outputs",
        "prune_expired_rows",
        "prune_drift_proposals",
    }
    declared = {job.command: job.owner_module for job in schedules.prune_jobs()}
    assert declared == {**commands, **MONITORING}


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
    owner = {job.command: job.as_owner for job in schedules.prune_jobs()}
    assert owner == {
        "prune_idempotency_keys": False,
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
        "monitoring_send_due": False,
        "monitoring_heartbeat": False,
        "monitoring_prune_deliveries": False,
    }
