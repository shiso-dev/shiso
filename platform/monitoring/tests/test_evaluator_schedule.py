"""M06-3 (2): the evaluator is one scheduled job every 60 seconds, declared the one way the
schedule mechanism of M06-0 has (a `SCHEDULES` entry that runs a management command); nothing else
starts it. Updates `workflows/tests/test_schedules.py` by the two ids below."""

from datetime import timedelta

import pytest
from django.core.management import call_command
from django.utils import timezone

from base import scheduling
from base.tests.authority_helpers import world as world  # noqa: F401
from monitoring.ingest import environment_uuid
from monitoring.models.metric import SubjectKind

from .alerts_helpers import DOWN, HEALTHY, array, incidents, pager, prepare, put_row, record_sends
from .monitoring_helpers import probe_position, probe_slot

pytestmark = pytest.mark.django_db


def test_the_evaluator_and_the_incident_prune_are_declared_in_the_monitoring_module():
    jobs = {job.id: job for job in scheduling.declared()}
    evaluate = jobs["shiso-monitoring-evaluate"]
    assert (evaluate.command, evaluate.every, evaluate.owner_module) == (
        "monitoring_evaluate", timedelta(seconds=60), "monitoring",
    )  # fmt: skip
    assert evaluate.role == "runtime"  # it writes incidents, not append-only tables
    assert jobs["shiso-monitoring-prune-incidents"].command == "monitoring_prune_incidents"


def test_the_command_runs_one_pass_at_the_current_time(world, monkeypatch):
    pager()
    record_sends(monkeypatch)
    prepare(timezone.now() - timedelta(days=1))
    env = world.envs["A1-stg"]
    probe_slot(env, f"e{env.pk}", 0)
    current = timezone.now().replace(second=0, microsecond=0)
    for back in range(9, 0, -1):
        values = DOWN if back <= 3 else HEALTHY
        cells = array({probe_position(0, name): value for name, value in values.items()})
        put_row(
            SubjectKind.ENVIRONMENT,
            environment_uuid(env.pk),
            current - timedelta(minutes=back),
            cells,
        )
    call_command("monitoring_evaluate")
    assert incidents("service_down").get().environment_id == env.pk
