"""The task queues and schedule ids of this installation. No Temporal here, so any process may read
them."""

from datetime import timedelta

from django.conf import settings

from base.runner.names import BACKGROUND

# SHISO_TASK_QUEUE lets a deployment (and each parallel test worker) keep to its own queue.
TASK_QUEUE = settings.SHISO_TASK_QUEUE
if ":" in TASK_QUEUE:  # schedule ids and the other queues are `<queue>:<name>`
    raise RuntimeError("SHISO_TASK_QUEUE must not contain ':'")
# The queue of the prune worker (`prune_worker.py`), the only worker that holds a secret: every job
# of another role than `runtime` is started on it (`worker.build_schedule`).
PRUNE_QUEUE = f"{TASK_QUEUE}:prune"
# The queue of the work nobody waits for (`run_background_worker`): it never holds the slots of what
# a person started.
BACKGROUND_QUEUE = f"{TASK_QUEUE}:{BACKGROUND}"
CONNECT_TIMEOUT = 15.0  # seconds
GRACEFUL_SHUTDOWN = timedelta(seconds=15)  # of each worker


def schedule_id(job_id: str) -> str:
    """A Temporal Schedule id of this installation: the queue keeps installations that share a
    namespace from touching each other's schedules."""
    return f"{TASK_QUEUE}:{job_id}"
