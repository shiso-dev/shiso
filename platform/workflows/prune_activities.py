"""The activities of PruneWorkflow: run one scheduled management command in a fresh process.

Two activities carry the name `run_prune`, one per worker (decision 0171, point 6):
- `run_plain_prune`, in the main worker, runs a job that needs no special role and refuses an
  `as_owner` one. It also hides database credentials it must not use from the child.
- `run_prune`, in the prune worker only (`prune_worker.py`), also runs the `as_owner` jobs, whose
  environment comes from `prune_owner.py`, a module the main worker never loads.
A run that fails for any reason is recorded as the audit event the job names (`failed_action`):
`retention.prune_failed` for a prune, `schedule.command_failed` for another command.
"""

import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from temporalio import activity
from temporalio.exceptions import ApplicationError

from base import scheduling
from base.accounts.services import system_actor
from base.audit import services as audit
from base.audit.models import AuditEvent
from monitoring import schedule_runs
from workflows.activities import _db, _non_retryable
from workflows.prune import COMMAND_ERROR

MANAGE = Path(__file__).resolve().parents[1] / "manage.py"
TIMEOUT_SECONDS = 29 * 60
OWNER_ENV_PREFIX = "SHISO_MIGRATE_"  # the schema owner's variables (`scripts/migrate.sh`)
PRUNE_ENV_PREFIX = "SHISO_PRUNE_DB_"  # the prune role's: only an `as_owner` child gets them
MAX_REASON = 500


def arguments(command: str) -> list[str]:
    """What `manage.py` is given for the job `command`."""
    generic = any(job.command == command and job.run for job in scheduling.prune_jobs())
    return ["prune", command] if generic else [command]


def _execute(command: str, env: dict[str, str]) -> str:
    """Run `manage.py <command>` with `env`; no secret goes on the command line. Returns its last
    line; a non-zero exit raises a non-retryable error."""
    argv = [sys.executable, str(MANAGE), *arguments(command)]
    # A backlog may need more than the runtime role's 30 s statement limit; PGOPTIONS overrides it.
    env = env | {"PGOPTIONS": "-c statement_timeout=0"}
    try:
        done = subprocess.run(
            argv, env=env, capture_output=True, text=True, timeout=TIMEOUT_SECONDS
        )
    except subprocess.TimeoutExpired as exc:  # a second try would hit the workflow timeout
        raise ApplicationError(
            f"{command} timed out", type=COMMAND_ERROR, non_retryable=True
        ) from exc
    if done.returncode:
        reason = f"{command} failed: {done.stderr.strip()[-MAX_REASON:]}"
        raise ApplicationError(reason, type=COMMAND_ERROR, non_retryable=True)
    lines = done.stdout.strip().splitlines()
    return lines[-1] if lines else ""


def _recorded(command: str, run: Callable[[], str]) -> str:
    """`run()`, and an audit event when it fails: a job that stops working must not be silent."""
    job = next((j for j in scheduling.prune_jobs() if j.command == command), None)
    try:
        line = run()
        if job:
            schedule_runs.record(job.id)  # DAT-4: the last good run
        return line
    except Exception as exc:
        audit.record(
            system_actor(), (job or scheduling.ScheduledJob).failed_action, ("command", command),
            outcome=AuditEvent.Outcome.FAILED, detail={"command": command, "reason": str(exc)},
        )  # fmt: skip
        raise


def _plain_env() -> dict[str, str]:
    return {
        k: v
        for k, v in os.environ.items()
        if not k.startswith((OWNER_ENV_PREFIX, PRUNE_ENV_PREFIX))
    }


@activity.defn(name="run_prune")
@_db
def run_plain_prune(command: str, as_owner: bool) -> str:
    """The main worker's `run_prune`."""

    def run() -> str:
        if as_owner:
            raise _non_retryable(f"{command} runs as shiso_prune: only the prune worker may")
        return _execute(command, _plain_env())

    return _recorded(command, run)


@activity.defn(name="run_prune")
@_db
def run_prune(command: str, as_owner: bool) -> str:
    """The prune worker's `run_prune`: any job, an `as_owner` one with the prune role."""

    def run() -> str:
        if not as_owner:
            return _execute(command, _plain_env())
        from workflows import prune_owner  # not at the top: the main worker imports this module

        return _execute(command, prune_owner.environment(command))

    return _recorded(command, run)


ALL: list[Callable[..., Any]] = [run_plain_prune]
