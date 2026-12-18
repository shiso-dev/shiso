"""Scheduled jobs, declared one way (decisions 0045, 0058, 0170).

A module lists its jobs in `SCHEDULES` in a `schedules.py` at its root, as `extensions.py` lists
its model extensions. The worker (`workflows/worker.py`) creates one Temporal Schedule for each
job of each loaded module; nothing else creates a schedule. This file holds plain data only: it
must not import `temporalio`, which only `workflows` may use.
"""

from dataclasses import dataclass, replace
from datetime import timedelta
from importlib import import_module
from importlib.util import find_spec

from django.conf import settings


@dataclass(frozen=True)
class ScheduledJob:
    id: str  # the Temporal Schedule id
    every: timedelta
    workflow: str  # the workflow's name; it lives in `workflows`
    args: tuple[str | bool, ...] = ()
    enabled_by: str = ""  # the setting that switches it on; blank is always on
    timeout: timedelta = timedelta(minutes=5)  # one run
    catchup: timedelta = timedelta(minutes=2)  # a gap (worker down) is caught up within this
    command: str = ""  # a prune job: the management command it runs
    as_owner: bool = False  # a prune job: it needs the schema-owning database role
    owner_module: str = ""  # filled in by `declared()`

    @property
    def enabled(self) -> bool:
        return not self.enabled_by or bool(getattr(settings, self.enabled_by))


def prune(command: str, every: timedelta, *, as_owner: bool = False) -> ScheduledJob:
    """A job that runs `manage.py <command>`. `as_owner`: the command deletes or updates rows the
    runtime role may not (append-only tables), so it runs as the schema owner, as
    `scripts/prune_*.sh` do."""
    return ScheduledJob(
        id="shiso-" + command.replace("_", "-"),
        every=every,
        workflow="PruneWorkflow",
        args=(command, as_owner),
        enabled_by="SHISO_PRUNE_SCHEDULES",
        timeout=timedelta(minutes=40),  # the 30-minute activity and a margin
        catchup=timedelta(hours=1),
        command=command,
        as_owner=as_owner,
    )


def declared() -> list[ScheduledJob]:
    """The jobs of every loaded module, in dependency order."""
    jobs: list[ScheduledJob] = []
    for module in settings.SHISO_MODULES:
        name = f"{module.name}.schedules"
        if find_spec(name) is not None:
            jobs += [replace(j, owner_module=module.name) for j in import_module(name).SCHEDULES]
    return jobs


def prune_jobs() -> list[ScheduledJob]:
    return [job for job in declared() if job.command]
