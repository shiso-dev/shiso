"""The main and the background Temporal worker: both run the workflows and activities the loaded
modules list in their `jobs.py`, each on its own queue. Only the main one makes the schedules. They
hold no secret but the runtime database password.

Imports temporalio, so it is loaded only by their commands, never by the web process.
"""

import asyncio
import dataclasses
import signal
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from importlib.util import find_spec
from typing import Any

from django.conf import settings
from django.db import connections
from temporalio import activity, workflow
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
from base.runner.errors import DATA_CONVERTER
from base.runner.queues import (
    BACKGROUND_QUEUE,
    CONNECT_TIMEOUT,
    GRACEFUL_SHUTDOWN,
    PRUNE_QUEUE,
    TASK_QUEUE,
    schedule_id,
)

SCHEDULE_PREFIX = schedule_id("")  # the ids of this installation's schedules


def _lists(module: Any) -> tuple[list[type], list[Callable[..., Any]]]:
    """`WORKFLOWS` and `ACTIVITIES` of the module's `jobs.py`; two empty lists without the file."""
    file = f"{module.name}.jobs"
    if find_spec(file) is None:
        return [], []
    try:
        jobs = import_module(file)
        return list(jobs.WORKFLOWS), list(jobs.ACTIVITIES)
    except Exception as exc:
        raise scheduling.refused(
            f"Module {module.name}: jobs.py cannot be used: {exc}", module
        ) from exc


def _temporal_name(module: Any, item: Any) -> str:
    """What Temporal calls a workflow or activity; two with one name would hide each other."""
    try:
        if isinstance(item, type):
            return f"workflow {workflow._Definition.must_from_class(item).name}"
        return f"activity {activity._Definition.must_from_callable(item).name}"
    except (TypeError, ValueError) as exc:
        raise scheduling.refused(
            f"Module {module.name}: jobs.py lists {item!r}, which is no workflow or activity",
            module,
        ) from exc


def collect(modules: Iterable[Any]) -> tuple[list[type], list[Callable[..., Any]]]:
    """The workflows and activities of the loaded modules, in dependency order. The worker never
    starts with fewer: a broken `jobs.py` or a name used twice stops it and names the modules."""
    workflows: list[type] = []
    activities: list[Callable[..., Any]] = []
    owners: dict[str, Any] = {}  # Temporal's name -> the module that brought it
    for module in modules:
        its_workflows, its_activities = _lists(module)
        for item in [*its_workflows, *its_activities]:
            name = _temporal_name(module, item)
            if name in owners:
                raise scheduling.refused(
                    f"Modules {owners[name].name} and {module.name} both list the {name} "
                    "in jobs.py",
                    module,
                    owners[name],
                )
            owners[name] = module
        workflows += its_workflows
        activities += its_activities
    return workflows, activities


WORKFLOWS, ACTIVITIES = collect(settings.SHISO_MODULES)


def build_schedule(job: scheduling.ScheduledJob) -> Schedule:
    """The one definition of a Temporal Schedule: every declared job (`base/scheduling.py`) is
    built here. A run still going when the next is due is skipped, and a gap (worker down) is not
    caught up with a burst: one run after it returns is enough."""
    return Schedule(
        action=ScheduleActionStartWorkflow(
            job.workflow,
            args=list(job.args),
            id=schedule_id(job.id),
            task_queue=TASK_QUEUE if job.role == scheduling.RUNTIME else PRUNE_QUEUE,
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


async def _connect() -> Client:
    # A polling activity keeps its connection while it sleeps, so every slot may hold one: the pool
    # must reach slots + 1, whatever SHISO_DB_POOL_MAX_SIZE says (it is read at the first query).
    pool = connections["default"].settings_dict["OPTIONS"].get("pool")
    if isinstance(pool, dict):
        pool["max_size"] = max(pool["max_size"], settings.SHISO_WORKER_ACTIVITY_SLOTS + 1)
    return await asyncio.wait_for(
        Client.connect(
            settings.TEMPORAL_ADDRESS,
            namespace=settings.TEMPORAL_NAMESPACE,
            data_converter=DATA_CONVERTER,
        ),
        CONNECT_TIMEOUT,
    )


async def _poll(client: Client, queue: str) -> None:
    """Poll until SIGTERM/SIGINT, then let running activities finish (up to GRACEFUL_SHUTDOWN)."""
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    with ThreadPoolExecutor(max_workers=settings.SHISO_WORKER_ACTIVITY_SLOTS) as pool:
        async with Worker(
            client,
            task_queue=queue,
            workflows=WORKFLOWS,
            activities=ACTIVITIES,
            activity_executor=pool,
            max_concurrent_activities=settings.SHISO_WORKER_ACTIVITY_SLOTS,
            graceful_shutdown_timeout=GRACEFUL_SHUTDOWN,
        ):
            print(f"worker polling {queue}", flush=True)
            await stop.wait()


async def probe() -> None:
    """What `--check` asks: Temporal answers. Importing this module has loaded the workflows."""
    await _connect()


async def serve() -> None:
    client = await _connect()
    await reconcile_schedules(client)
    await _poll(client, TASK_QUEUE)


async def serve_background() -> None:
    await _poll(await _connect(), BACKGROUND_QUEUE)
