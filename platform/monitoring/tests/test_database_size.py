"""M06-2 (i): the hourly size watch stores one `platform` row; a row in a default partition is
reported. The job is the one monitoring schedules every hour besides `monitoring_partitions`, and
it is a management command (assumed: the brief says only "a job in monitoring/schedules.py")."""

from datetime import datetime, timedelta

import pytest
from django.apps import apps
from django.core.management import call_command

from base import scheduling
from fleet.tests.agents_helpers import make_agent

from .monitoring_helpers import NIL, RAW, UTC, agent_sample, at, rows

pytestmark = pytest.mark.django_db


def watch() -> scheduling.ScheduledJob:
    jobs = [
        j
        for j in scheduling.declared()
        if j.owner_module == "monitoring" and j.command and j.command != "monitoring_partitions"
    ]
    assert len(jobs) == 1 and jobs[0].every == timedelta(hours=1), jobs
    return jobs[0]


def test_the_hourly_job_stores_one_platform_row_with_the_database_size():
    call_command("monitoring_partitions")
    call_command(watch().command)
    platform = rows(RAW, "subject_id = %s", NIL)
    assert len(platform) == 1
    position = (
        apps.get_model("monitoring", "Metric").objects.get(key="platform.database_bytes").position
    )
    size = at(platform[0]["v"], position)
    assert size is not None and size > 0


def test_a_row_in_the_default_partition_is_reported():
    agent, _ = make_agent()
    long_ago = datetime(2020, 3, 4, 5, 6, tzinfo=UTC)
    agent.on_samples([agent_sample(long_ago, **{"host.processes": 3})], long_ago)
    from io import StringIO  # noqa: PLC0415

    out = StringIO()
    call_command(watch().command, stdout=out)
    assert "default" in out.getvalue().lower()
