"""Without `run_background_worker` the automatic scans do not begin. The job that starts them still
runs, on the main worker, so it says so itself: it records no good run, and the alert about jobs
that miss their runs opens. It closes when the worker is back."""

from datetime import datetime, timedelta
from typing import Any, cast

import pytest
from django.core.cache import cache
from django.utils import timezone

from base import scheduling
from base.runner import runs
from discovery.observation import rescan_stale_after
from discovery.schedules import RESCAN
from discovery.tests.test_rescans_that_wait import begin, waiting
from discovery.tests.test_system_actor_rescan import live_adopted_host
from monitoring import evaluator, heartbeat
from monitoring.tests.alerts_helpers import incidents, pager, prepare, record_sends
from workflows import discovery_activities

pytestmark = pytest.mark.django_db
KEY = runs.KEY.format(RESCAN.id)
# without the part that closes the connection, which a test cannot open again
start_rescans = cast(Any, discovery_activities.start_rescans).__wrapped__


@pytest.fixture(autouse=True)
def _only_the_rescan(monkeypatch, settings):
    settings.SHISO_DISCOVERY_SCHEDULE = True
    monkeypatch.setattr(scheduling, "declared", lambda: [RESCAN])
    yield
    cache.delete_many([KEY, runs.ANY_JOB])


def last_run() -> datetime:
    found = runs.last_success(RESCAN.id)
    assert found is not None
    return found


def a_good_run(ago: timedelta) -> None:
    cache.set(KEY, timezone.now() - ago, timeout=None)


def test_the_alert_opens_while_no_scan_begins_and_closes_when_the_worker_is_back(monkeypatch):
    pager()
    record_sends(monkeypatch)
    prepare()
    host = live_adopted_host()
    operation = waiting(host, rescan_stale_after() * 2)
    a_good_run(timedelta(minutes=10))
    before = last_run()

    start_rescans()
    assert last_run() == before
    evaluator.evaluate(timezone.now())
    (found,) = incidents("schedule_stale")
    assert found.state == "open" and RESCAN.id in found.subject
    assert not heartbeat.is_healthy()

    begin(operation)
    start_rescans()
    assert last_run() > before
    for minute in range(1, 5):  # three whole minutes after that run are good
        evaluator.evaluate(last_run() + timedelta(minutes=minute))
    found.refresh_from_db()
    assert found.state == "recovered"
    assert heartbeat.is_healthy()


def test_the_job_records_its_run_when_nothing_waits():
    a_good_run(timedelta(minutes=10))
    before = last_run()
    live_adopted_host()
    start_rescans()
    assert last_run() > before
