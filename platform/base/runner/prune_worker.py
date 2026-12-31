"""Temporal worker of the jobs that need a secret (decisions 0171 point 6, 0182 point 3): runs
PruneWorkflow and its `run_prune` activity on a task queue of its own, and nothing else. The main
worker creates the schedules and holds no secret; this one holds those of `roles.py`, and refuses to
start without the one an enabled job needs. It loads no module's `jobs.py`.

Imports temporalio, so it is loaded only by the `run_prune_worker` command.
"""

import asyncio
import signal
from concurrent.futures import ThreadPoolExecutor

from django.conf import settings
from temporalio.client import Client
from temporalio.worker import Worker

from base.runner import prune_activities, roles
from base.runner.errors import DATA_CONVERTER
from base.runner.prune import TASK_QUEUE as TASK_QUEUE
from base.runner.prune import PruneWorkflow
from base.runner.queues import CONNECT_TIMEOUT, GRACEFUL_SHUTDOWN

# Prunes are rare: not sized by SHISO_WORKER_ACTIVITY_SLOTS.
PRUNE_ACTIVITY_THREADS = 8
WORKFLOWS = [PruneWorkflow]
ACTIVITIES = [prune_activities.run_prune]
check_secrets = roles.check  # also what `--check` asks first


async def probe() -> Client:
    """The secrets are there and Temporal answers; nothing is started (`--check`)."""
    roles.check()
    return await asyncio.wait_for(
        Client.connect(
            settings.TEMPORAL_ADDRESS,
            namespace=settings.TEMPORAL_NAMESPACE,
            data_converter=DATA_CONVERTER,
        ),
        CONNECT_TIMEOUT,
    )


async def serve() -> None:
    """Poll until SIGTERM/SIGINT, then let a running prune finish (up to GRACEFUL_SHUTDOWN)."""
    client = await probe()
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
