"""Temporal worker for the operation workflows: runs OperationWorkflow and its activities.

Imports temporalio, so it is loaded only by the `run_worker` command, never by the web process.
"""

import asyncio
import dataclasses
import signal
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from django.conf import settings
from django.db import connections
from temporalio.client import (
    Client,
    Schedule,
    ScheduleActionStartWorkflow,
    ScheduleAlreadyRunningError,
    ScheduleIntervalSpec,
    ScheduleOverlapPolicy,
    SchedulePolicy,
    ScheduleSpec,
    ScheduleUpdate,
)
from temporalio.service import RPCError, RPCStatusCode
from temporalio.worker import Worker

from base import scheduling
from fleet.operations.dispatch import CONNECT_TIMEOUT, TASK_QUEUE, schedule_id
from workflows import activities, discovery_activities, prune_activities
from workflows.discovery import HostDiscoveryWorkflow
from workflows.operation import OperationWorkflow
from workflows.prune import TASK_QUEUE as PRUNE_QUEUE
from workflows.prune import PruneWorkflow
from workflows.rescan import RescanWorkflow
from workflows.sweep import LeaseSweepWorkflow

GRACEFUL_SHUTDOWN = timedelta(seconds=15)
SCHEDULE_PREFIX = schedule_id("")  # the ids of this installation's schedules
WORKFLOWS = [
    OperationWorkflow,
    HostDiscoveryWorkflow,
    LeaseSweepWorkflow,
    RescanWorkflow,
    PruneWorkflow,
]
ACTIVITIES = [*activities.ALL, *discovery_activities.ALL, *prune_activities.ALL]


def build_schedule(job: scheduling.ScheduledJob) -> Schedule:
    """The one definition of a Temporal Schedule: every declared job (`base/scheduling.py`) is
    built here. A run still going when the next is due is skipped, and a gap (worker down) is not
    caught up with a burst: one run after it returns is enough."""
    return Schedule(
        action=ScheduleActionStartWorkflow(
            job.workflow,
            args=list(job.args),
            id=schedule_id(job.id),
            task_queue=PRUNE_QUEUE if job.as_owner else TASK_QUEUE,
            execution_timeout=job.timeout,
        ),
        spec=ScheduleSpec(intervals=[ScheduleIntervalSpec(every=job.every)]),
        policy=SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP, catchup_window=job.catchup),
    )


async def ensure_schedule(client: Client, schedule_id: str, schedule: Schedule) -> None:
    """Create a schedule, or bring an existing one to this definition, keeping the state (paused or
    not) an operator gave it. Idempotent, so every worker start (and every replica) may call it."""
    try:
        await client.create_schedule(schedule_id, schedule)
    except ScheduleAlreadyRunningError:
        await client.get_schedule_handle(schedule_id).update(
            lambda current: ScheduleUpdate(
                schedule=dataclasses.replace(schedule, state=current.description.schedule.state)
            )
        )


async def _is_ours(client: Client, entry_id: str) -> bool:
    """A schedule of this installation: it has our id prefix, or it is an older bare id (before
    ids carried the queue): the id of a declared job, with an action on our main or prune queue."""
    if entry_id.startswith(SCHEDULE_PREFIX):
        return True
    if entry_id not in {job.id for job in scheduling.declared()}:  # not ours, or not an old id
        return False
    action = (await client.get_schedule_handle(entry_id).describe()).schedule.action
    return getattr(action, "task_queue", None) in (TASK_QUEUE, PRUNE_QUEUE)


async def reconcile_schedules(client: Client) -> None:
    """Make this installation's schedules on the server equal the enabled declared jobs: a job that
    was removed or switched off is deleted, the others are created or updated. Schedules of other
    installations (another queue prefix) are left alone. Bare-id schedules left by an older version
    are deleted when they run on this installation's queues; the prefixed ones replace them."""
    wanted = {
        schedule_id(job.id): build_schedule(job) for job in scheduling.declared() if job.enabled
    }
    async for entry in await client.list_schedules():
        if entry.id not in wanted and await _is_ours(client, entry.id):
            try:
                await client.get_schedule_handle(entry.id).delete()
            except RPCError as exc:
                if exc.status != RPCStatusCode.NOT_FOUND:  # gone already: another start got there
                    raise
    for wanted_id, schedule in wanted.items():
        await ensure_schedule(client, wanted_id, schedule)


async def serve() -> None:
    """Poll until SIGTERM/SIGINT, then let running activities finish (up to GRACEFUL_SHUTDOWN)."""
    # A polling activity keeps its connection while it sleeps, so every slot may hold one: the pool
    # must reach slots + 1, whatever SHISO_DB_POOL_MAX_SIZE says (it is read at the first query).
    pool = connections["default"].settings_dict["OPTIONS"].get("pool")
    if isinstance(pool, dict):
        pool["max_size"] = max(pool["max_size"], settings.SHISO_WORKER_ACTIVITY_SLOTS + 1)
    client = await asyncio.wait_for(
        Client.connect(settings.TEMPORAL_ADDRESS, namespace=settings.TEMPORAL_NAMESPACE),
        CONNECT_TIMEOUT,
    )
    await reconcile_schedules(client)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    with ThreadPoolExecutor(max_workers=settings.SHISO_WORKER_ACTIVITY_SLOTS) as pool:
        async with Worker(
            client,
            task_queue=TASK_QUEUE,
            workflows=WORKFLOWS,
            activities=ACTIVITIES,
            activity_executor=pool,
            max_concurrent_activities=settings.SHISO_WORKER_ACTIVITY_SLOTS,
            graceful_shutdown_timeout=GRACEFUL_SHUTDOWN,
        ):
            print(f"worker polling {TASK_QUEUE}", flush=True)
            await stop.wait()
