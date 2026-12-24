"""The secrets of the jobs that need one, by the role a job declares (`base/scheduling.py`,
decisions 0171 point 6 and 0182 point 3). A job's process gets its own role's secret and no other.

Only the prune worker (`prune_worker.py`) loads this module. No role gives the schema owner's
password.
"""

import os
from pathlib import Path

from base import scheduling
from base.runner.errors import _non_retryable
from base.runner.prune_activities import plain_environment

SECRETS = {  # each may be a variable or, with `_FILE` after its name, a file that holds it
    scheduling.PRUNE: "SHISO_PRUNE_DB_PASSWORD",
    scheduling.BACKUP: "SHISO_RECOVERY_KEY",
}


def _held(role: str) -> dict[str, str]:
    """The secret's variables, as this worker was given them."""
    names = (SECRETS[role], f"{SECRETS[role]}_FILE")
    return {name: os.environ[name] for name in names if os.environ.get(name, "").strip()}


def secrets(role: str) -> list[str]:
    """The values themselves, from the variable and from the file. The recovery key is a list
    (settings.py): each key of it counts, because a text can show one alone."""
    found = []
    for name, value in _held(role).items():
        if name.endswith("_FILE"):
            try:
                value = Path(value.strip()).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue  # as if it were not set
        parts = value.split(",") if role == scheduling.BACKUP else [value]
        found += [part.strip() for part in parts if part.strip()]
    return found


def environment(job: scheduling.ScheduledJob) -> dict[str, str]:
    """The environment of a run of `job`."""
    if not secrets(job.role):
        raise _non_retryable(f"{job.command} needs {SECRETS[job.role]} in the prune worker")
    return plain_environment() | _held(job.role)


def check() -> None:
    """Refuse to start without the secret of an enabled job's role, and name the jobs."""
    for role, name in SECRETS.items():
        jobs = [job.id for job in scheduling.prune_jobs() if job.role == role and job.enabled]
        if jobs and not secrets(role):
            raise RuntimeError(f"{name} is not set; these enabled jobs need it: {', '.join(jobs)}")
