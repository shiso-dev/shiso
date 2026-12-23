"""Temporal worker of the prunes of append-only data (decisions 0171 point 6, 0182 point 3): runs
PruneWorkflow and its `run_prune` activity on a task queue of its own, and nothing else. The main
worker creates the schedules and needs no password of the role `shiso_prune`; this one does, and
refuses to start without it when an `as_owner` job is enabled.

Imports temporalio, so it is loaded only by the `run_prune_worker` command.
"""

import asyncio
import signal
from concurrent.futures import ThreadPoolExecutor

from django.conf import settings
from temporalio.client import Client
from temporalio.worker import Worker

from base import scheduling
from fleet.operations.dispatch import CONNECT_TIMEOUT
from workflows import prune_activities, prune_owner
from workflows.prune import TASK_QUEUE as TASK_QUEUE
from workflows.prune import PruneWorkflow
from workflows.worker import GRACEFUL_SHUTDOWN

# Prunes are rare: not sized by SHISO_WORKER_ACTIVITY_SLOTS.
PRUNE_ACTIVITY_THREADS = 8
WORKFLOWS = [PruneWorkflow]
ACTIVITIES = [prune_activities.run_prune]


def check_password() -> None:
    jobs = [job.id for job in scheduling.prune_jobs() if job.as_owner and job.enabled]
    if jobs and not prune_owner.password():
        raise RuntimeError(
            f"{prune_owner.PASSWORD_VARIABLE} is not set; the enabled append-only prunes need it: "
            + ", ".join(jobs)
        )


async def serve() -> None:
    """Poll until SIGTERM/SIGINT, then let a running prune finish (up to GRACEFUL_SHUTDOWN)."""
    check_password()
    client = await asyncio.wait_for(
        Client.connect(settings.TEMPORAL_ADDRESS, namespace=settings.TEMPORAL_NAMESPACE),
        CONNECT_TIMEOUT,
    )
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    with ThreadPoolExecutor(max_workers=PRUNE_ACTIVITY_THREADS) as pool:
        async with Worker(
            client,
            task_queue=TASK_QUEUE,
            workflows=WORKFLOWS,
            activities=ACTIVITIES,
            activity_executor=pool,
            max_concurrent_activities=PRUNE_ACTIVITY_THREADS,
            graceful_shutdown_timeout=GRACEFUL_SHUTDOWN,
        ):
            print(f"prune worker polling {TASK_QUEUE}", flush=True)
            await stop.wait()
