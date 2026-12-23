"""The activities of PruneWorkflow: run one management command in a fresh process.

Two activities carry the name `run_prune`, one per worker (decision 0171, point 6):
- `run_plain_prune`, in the main worker, runs only jobs of the role `runtime`;
- `run_prune`, in the prune worker only (`prune_worker.py`), runs every job. A job of another role
  is given that role's secret by `roles.py`, a module the main worker never loads.
What a job may do is what its module declared (`schedules.py`), never what the caller says: a
command no module declares is refused. A run that fails for any reason is recorded as the audit
event the job names (`failed_action`): `retention.prune_failed` for a prune,
`schedule.command_failed` for another command.
"""

import logging
import os
import subprocess
import sys
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import copy_context
from datetime import timedelta
from pathlib import Path
from threading import Event, Thread

from temporalio import activity
from temporalio.exceptions import ApplicationError

from base import scheduling
from base.accounts.services import system_actor
from base.audit import services as audit
from base.audit.models import AuditEvent
from base.audit.redaction import cut_values, scrub_error_text
from base.runner import runs
from base.runner.errors import _db, _non_retryable
from base.runner.names import COMMAND_LIMIT
from base.runner.prune import COMMAND_ERROR

MANAGE = Path(__file__).resolve().parents[2] / "manage.py"
logger = logging.getLogger(__name__)
BEAT_SECONDS = 10.0  # Temporal starts the job again after a minute without a sign of life
# No command gets these from its worker, in either form (`_FILE` too): the schema owner's
# (`scripts/migrate.sh`), the prune role's and the recovery key. `roles.py` adds a job's own one.
SECRET_PREFIXES = ("SHISO_MIGRATE_", "SHISO_PRUNE_DB_", "SHISO_RECOVERY_KEY")
MAX_REASON = 500
MAX_NAME = 64  # what an audit row holds of an unknown command


def _arguments(job: scheduling.ScheduledJob) -> list[str]:
    """What `manage.py` is given for `job`."""
    return ["prune", job.command] if job.run else [job.command]


def _clean(text: str, secrets: Iterable[str]) -> str:
    """`text` without a secret: the values the command was given, then what every error loses.
    Temporal keeps results and errors, so both go through here. A value the command encoded (as
    base64, for example) is not recognised."""
    return scrub_error_text(cut_values(text, secrets))


def _already_used() -> timedelta:
    """What earlier attempts took of the limit, by Temporal's own clock."""
    if not activity.in_activity():
        return timedelta(0)
    info = activity.info()
    return info.started_time - info.scheduled_time


@contextmanager
def _sign_of_life() -> Iterator[None]:
    """Tell Temporal every few seconds that the command still runs. `subprocess.run` holds this
    thread, so a second one does it."""
    if not activity.in_activity():
        yield
        return
    ended = Event()

    def report() -> None:
        while not ended.wait(BEAT_SECONDS):
            try:
                activity.heartbeat()
            except Exception:  # the worker was busy; silence for good would start a second run
                logger.warning("A sign of life was not sent", exc_info=True)

    thread = Thread(target=copy_context().run, args=(report,), daemon=True)
    thread.start()
    try:
        yield
    finally:
        ended.set()
        thread.join()


def _execute(
    job: scheduling.ScheduledJob,
    env: dict[str, str],
    secrets: Iterable[str] = (),
    *,
    limit: int = COMMAND_LIMIT,
) -> str:
    """Run the command of `job` with `env`; no secret goes on the command line. Returns its last
    line; a non-zero exit, or a run past its limit, raises a non-retryable error."""

    def failed(text: str) -> ApplicationError:
        return ApplicationError(_clean(text, secrets), type=COMMAND_ERROR, non_retryable=True)

    # `limit` is what the run was started with, and its activity ends a minute after that: a job
    # that declares more by now gets it from its next run on. It never gets more than it declares.
    whole = min(timedelta(seconds=limit), job.limit)
    left = (whole - _already_used()).total_seconds()
    if left <= 0:
        raise failed(f"{job.command} had no time left of its limit of {whole}")
    # A backlog may need more than the runtime role's 30 s statement limit; PGOPTIONS overrides it.
    env = env | {"PGOPTIONS": "-c statement_timeout=0"}
    argv = [sys.executable, str(MANAGE), *_arguments(job)]
    try:
        with _sign_of_life():
            done = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=left)
    except subprocess.TimeoutExpired:  # `from None`: it holds what the command printed
        raise failed(f"{job.command} was stopped: it passed its limit of {whole}") from None
    if done.returncode:  # cleaned before it is cut: half a secret would not be found
        reason = _clean(done.stderr, secrets).strip()[-MAX_REASON:]
        raise failed(f"{job.command} failed: {reason}")
    lines = _clean(done.stdout, secrets).strip().splitlines()
    return lines[-1] if lines else ""


def _declared(command: str) -> scheduling.ScheduledJob:
    for job in scheduling.prune_jobs():
        if job.command == command:
            return job
    raise _non_retryable("no loaded module declares this command")


def _recorded(command: str, run: Callable[[scheduling.ScheduledJob], str]) -> str:
    """`run(job)`, and an audit event when it fails: a job that stops working must not be silent."""
    failed = scheduling.ScheduledJob.failed_action
    try:
        job = _declared(command)
        failed = job.failed_action
        line = run(job)
        runs.record(job.id)  # DAT-4: the last good run
        return line
    except Exception as exc:
        name = "".join(c for c in command if c.isprintable())[:MAX_NAME]  # it may be anything
        audit.record(
            system_actor(), failed, ("command", name),
            outcome=AuditEvent.Outcome.FAILED, detail={"command": name, "reason": str(exc)},
        )  # fmt: skip
        raise


def plain_environment() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith(SECRET_PREFIXES)}


# `no_thread_cancel_exception`: a run Temporal gave up is not interrupted. Its command goes on, so
# the record must say how it ended.
@activity.defn(name="run_prune", no_thread_cancel_exception=True)
@_db
def run_plain_prune(command: str, special: bool, limit: int = COMMAND_LIMIT) -> str:
    """The main worker's `run_prune`."""

    def run(job: scheduling.ScheduledJob) -> str:
        if job.role != scheduling.RUNTIME:
            raise _non_retryable(f"{command} has the role {job.role}: only the prune worker may")
        return _execute(job, plain_environment(), limit=limit)

    return _recorded(command, run)


@activity.defn(name="run_prune", no_thread_cancel_exception=True)
@_db
def run_prune(command: str, special: bool, limit: int = COMMAND_LIMIT) -> str:
    """The prune worker's `run_prune`: any job, with the secret of its role."""

    def run(job: scheduling.ScheduledJob) -> str:
        if job.role == scheduling.RUNTIME:
            return _execute(job, plain_environment(), limit=limit)
        from base.runner import roles  # not at the top: the main worker imports this module

        return _execute(job, roles.environment(job), roles.secrets(job.role), limit=limit)

    return _recorded(command, run)
