"""C4 / decisions 0045 and 0058: the 15-minute re-scan is a Temporal Schedule the worker creates,
and what it starts is an ordinary scan. Real dev Temporal server, worker and dispatcher; the agent
is an answering thread (as in `test_discovery_workflow.py`). The schedule is global to the Temporal
namespace and starts scans in whatever database its worker uses, so only these tests ask a worker
for it (`dispatcher_env` switches it off), delete it before and after, and must not run alongside
another pytest run against the same server.
"""

from collections.abc import Iterator
from datetime import timedelta
from itertools import count
from typing import Any

import pytest
from temporalio.client import (
    ScheduleActionStartWorkflow,
    ScheduleIntervalSpec,
    ScheduleOverlapPolicy,
    ScheduleSpec,
    ScheduleUpdate,
)

from base.accounts.services import system_actor
from base.tests.a5_harness import make_worker, wait_until
from base.tests.discovery_workflow_helpers import outputs
from base.tests.outbox_helpers import (
    admin_and_client,
    committed,
    dispatch_once,
    run_async,
    temporal,
    workflow_ids,
)
from base.tests.workflow_helpers import outcome
from discovery import adoption
from discovery.models import DriftProposal, Resource, Scan
from discovery.rescan import offset
from fleet.operations.models import Operation
from fleet.tests.agents_helpers import make_agent as enrolled_agent
from fleet.tests.agents_helpers import make_host
from fleet.tests.discovery_workflow_helpers import answering, start_scan
from fleet.tests.outbox_helpers import workflow_id_of
from workflows.rescan import INTERVAL, SCHEDULE_ID, RescanWorkflow

pytestmark = pytest.mark.integration
admin_and_client, workflow_ids, make_worker = admin_and_client, workflow_ids, make_worker
WITH_SCHEDULE = {"SHISO_DISCOVERY_SCHEDULE": "1"}


def handle() -> Any:
    return temporal().get_schedule_handle(SCHEDULE_ID)


def delete_schedule() -> None:
    try:
        run_async(handle().delete())
    except Exception:  # not there
        pass


@pytest.fixture
def no_schedule() -> Iterator[None]:
    delete_schedule()
    yield
    delete_schedule()


def describe() -> Any:
    return run_async(handle().describe())


def exists() -> bool:
    try:
        describe()
        return True
    except Exception:
        return False


def listed() -> int:
    async def count() -> int:
        return sum([1 async for s in await temporal().list_schedules() if s.id == SCHEDULE_ID])

    return int(run_async(count()))


@committed
def test_the_schedule_exists_once_after_two_worker_starts_and_is_brought_back_to_the_definition(
    no_schedule, make_worker
):
    assert not exists()
    first = make_worker(**WITH_SCHEDULE)
    wait_until(exists, "the worker to create the schedule", 60)
    first.stop()
    make_worker(**WITH_SCHEDULE)  # a second start (or a second replica) must not fail or duplicate

    def slower(update: Any) -> Any:
        schedule = update.description.schedule
        schedule.spec = ScheduleSpec(intervals=[ScheduleIntervalSpec(every=timedelta(hours=1))])
        return ScheduleUpdate(schedule=schedule)

    run_async(handle().update(slower))  # someone edits it; the next start puts it right
    make_worker(**WITH_SCHEDULE)
    wait_until(
        lambda: describe().schedule.spec.intervals[0].every == INTERVAL, "the definition", 60
    )
    schedule = describe().schedule
    assert INTERVAL == timedelta(minutes=1) and listed() == 1
    assert isinstance(schedule.action, ScheduleActionStartWorkflow)
    assert schedule.action.workflow == RescanWorkflow.__name__
    assert schedule.policy.overlap == ScheduleOverlapPolicy.SKIP and not schedule.state.paused


@committed
def test_a_worker_without_the_setting_leaves_no_schedule(no_schedule, make_worker):
    make_worker()  # the default of the tests: SHISO_DISCOVERY_SCHEDULE=0
    import time

    time.sleep(8)
    assert not exists()


@committed
def test_a_scheduled_rescan_updates_last_seen_and_status_and_proposes_drift_only(
    admin_and_client, workflow_ids, no_schedule, make_worker
):
    admin, _ = admin_and_client
    # The schedule runs every minute and a host is due once its offset in the 15-minute slot has
    # passed (0124); a host whose offset is 0 is due at whatever minute the trigger lands.
    always_due = next(i for i in count(10**9) if offset(i) == 0)
    agent, _ = enrolled_agent(host=make_host(enrolled=True, pk=always_due))
    make_worker(**WITH_SCHEDULE)
    make_worker("run_background_worker")  # the automatic scan runs there
    wait_until(exists, "the schedule", 60)
    first = outputs()
    with answering(agent, first):  # the first scan, started by hand
        _, workflow_id = start_scan(admin, agent, workflow_ids)
        assert outcome(workflow_id) == "succeeded"
    runtime = Resource.objects.get(kind="runtime", name="odoo18.service")
    adoption.change_resource(admin, runtime.pk, "accept", {})
    adopted = Resource.objects.get(pk=runtime.pk)
    assert adopted.state == "adopted" and adopted.status["active_state"] != "failed"

    changed = outputs()  # the unit fails and its port changes between two scans
    cfg = next(
        c for c in changed["discover.odoo_files"]["configs"]["items"]
        if c["path"] == "/opt/acme/odoo.conf"
    )  # fmt: skip
    cfg["fields"]["http_port"] = "8070"
    unit = next(
        u for u in changed["discover.systemd"]["units"]["items"] if u["unit"] == "odoo18.service"
    )
    unit["active_state"] = "failed"
    with answering(agent, changed):
        run_async(handle().trigger())  # the schedule fires (every 15 minutes in real life)
        rescans: list[Operation] = []

        def started() -> bool:
            dispatch_once()  # the dispatcher process delivers the start event of the new operation
            rescans[:] = Operation.objects.filter(idempotency_key__startswith="rescan:")
            return bool(rescans)

        wait_until(started, "the schedule to start a scan", 90)
        (rescan,) = rescans
        workflow_ids.append(workflow_id_of(rescan))
        assert (rescan.action_type, rescan.principal_id) == ("host.discover", system_actor().pk)
        assert rescan.targets == [{"type": "host", "id": agent.host_id}]
        wait_until(
            lambda: dispatch_once() and Scan.objects.filter(operation=rescan).exists(), "scan"
        )
        assert outcome(workflow_id_of(rescan)) == "succeeded"

    after = Resource.objects.get(pk=runtime.pk)
    assert after.last_seen > adopted.last_seen and after.last_scan.operation_id == rescan.pk
    assert after.status["active_state"] == "failed"  # status follows the host
    assert after.attributes["http_port"] == "8069"  # the adopted attributes do not
    assert (after.state, after.environment_id, after.corrections) == ("adopted", None, {})
    (proposal,) = DriftProposal.objects.filter(resource=after)
    assert proposal.changes == {"http_port": {"from": "8069", "to": "8070"}}
