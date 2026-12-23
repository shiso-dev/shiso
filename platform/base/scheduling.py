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
    # a prune that `manage.py prune <command>` runs (without `run`: `manage.py <command>`)
    run: str = ""  # dotted path of `run(*, batch_size, dry_run[, days]) -> int | Counter`
    days: str = ""  # the setting that holds its age; blank has none
    noun: str = "rows"  # what `run` counts, when it returns a number
    verbs: tuple[str, str] = ("deleted", "would delete")
    needs: tuple[tuple[str, str], ...] = ()  # (table or function, privilege) the app role lacks
    owner_module: str = ""  # filled in by `declared()`

    @property
    def enabled(self) -> bool:
        return not self.enabled_by or bool(getattr(settings, self.enabled_by))


def prune(
    command: str,
    every: timedelta,
    *,
    as_owner: bool = False,
    run: str = "",
    days: str = "",
    noun: str = "rows",
    verbs: tuple[str, str] = ("deleted", "would delete"),
    needs: tuple[tuple[str, str], ...] = (),
) -> ScheduledJob:
    """A job that runs `manage.py prune <command>` when it names `run`, else `manage.py <command>`.
    `as_owner`: it removes what the runtime role may not (append-only tables), so it runs in the
    prune worker, which holds the password of the database role `shiso_prune`."""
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
        run=run,
        days=days,
        noun=noun,
        verbs=verbs,
        needs=needs,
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
