"""Scheduled jobs, declared one way (decisions 0045, 0058, 0170).

A module lists its jobs in `SCHEDULES` in a `schedules.py` at its root, as `extensions.py` lists
its model extensions. The main worker (`base/runner/worker.py`) creates one Temporal Schedule for
each job of each loaded module; nothing else creates a schedule. This file holds plain data only: it
must not import `temporalio`. A module's own workflows and activities are in its `jobs.py`.
"""

from dataclasses import dataclass, replace
from datetime import timedelta
from importlib import import_module
from importlib.util import find_spec
from typing import Any

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from base.runner.names import COMMAND_LIMIT

# Which secret a job's process is given (`base/runner/roles.py`). Only `runtime` runs in the main
# worker; the others run in the prune worker, which holds the secrets.
RUNTIME = "runtime"  # none
PRUNE = "prune"  # the password of the database role `shiso_prune`
BACKUP = "backup"  # the recovery key, which opens every backup: SHISO's own modules only
ROLES = (RUNTIME, PRUNE, BACKUP)
COMMAND_WORKFLOW = "PruneWorkflow"  # runs a management command; all the prune worker serves


@dataclass(frozen=True)
class ScheduledJob:
    id: str  # the Temporal Schedule id
    every: timedelta
    workflow: str  # the workflow's name; some module's `jobs.py` lists it
    args: tuple[str | bool | int, ...] = ()
    enabled_by: str = ""  # the setting that switches it on; blank is always on
    timeout: timedelta = timedelta(minutes=5)  # one run
    catchup: timedelta = timedelta(minutes=2)  # a gap (worker down) is caught up within this
    command: str = ""  # the management command it runs
    role: str = RUNTIME  # one of `ROLES`
    limit: timedelta = timedelta(seconds=COMMAND_LIMIT)  # how long the command may run
    failed_action: str = "schedule.command_failed"  # the audit event of a failed command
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


def command_job(
    command: str,
    every: timedelta,
    *,
    role: str = RUNTIME,
    limit: timedelta = ScheduledJob.limit,
    failed_action: str = ScheduledJob.failed_action,
) -> ScheduledJob:
    """A job that runs `manage.py <command>` and is no prune: switching the prunes off leaves it on.
    `role`: another than `runtime` runs in the prune worker, and its process is given the secret of
    that role. The second argument only tells whether it is another; the worker goes by the
    declaration. `limit`: how long the command may run, all attempts together; what a job of hours
    must bear is in `docs/modules/write-your-first-module.md`. `failed_action`: an audit type of the
    module's own, which keeps `command` and `reason`."""
    seconds = int(limit.total_seconds())
    return ScheduledJob(
        id="shiso-" + command.replace("_", "-"),
        every=every,
        workflow=COMMAND_WORKFLOW,
        args=(command, role != RUNTIME, *([] if seconds == COMMAND_LIMIT else [seconds])),
        enabled_by="SHISO_COMMAND_SCHEDULES",
        timeout=limit + timedelta(minutes=11),  # the activity's (limit + 1) and a margin
        catchup=timedelta(hours=1),
        command=command,
        role=role,
        limit=limit,
        failed_action=failed_action,
    )


def prune(
    command: str,
    every: timedelta,
    *,
    role: str = RUNTIME,
    limit: timedelta = ScheduledJob.limit,
    run: str = "",
    days: str = "",
    noun: str = "rows",
    verbs: tuple[str, str] = ("deleted", "would delete"),
    needs: tuple[tuple[str, str], ...] = (),
) -> ScheduledJob:
    """A job that removes old rows. It runs `manage.py prune <command>` when it names `run`, else
    `manage.py <command>`. `role="prune"`: from tables the runtime role may not delete from."""
    return replace(
        command_job(command, every, role=role, limit=limit),
        enabled_by="SHISO_PRUNE_SCHEDULES",
        failed_action="retention.prune_failed",
        run=run,
        days=days,
        noun=noun,
        verbs=verbs,
        needs=needs,
    )


def _is_add_on(module: Any) -> bool:
    return bool(module.path.parent != settings.BASE_DIR)


def refused(text: str, *modules: Any) -> ImproperlyConfigured:
    """The error that stops the start over a declaration of `modules`. Without a running SHISO
    nobody can uninstall an add-on, so the text says the way out."""
    if add_on := next(filter(_is_add_on, modules), None):
        text += (
            f". To start SHISO again, remove the folder of the add-on {add_on.name} from "
            "SHISO_ADDONS_PATH, and the folder of every add-on that depends on it"
        )
    return ImproperlyConfigured(text)


def _check(module: Any, job: ScheduledJob, taken: dict[str, Any]) -> None:
    if job.role not in ROLES:
        raise refused(
            f"Module {module.name}: the job {job.id} names the role {job.role!r}; "
            f"the roles are {', '.join(ROLES)}",
            module,
        )
    if job.role == BACKUP and _is_add_on(module):
        raise refused(
            f"Module {module.name} is an add-on, so its job {job.id} may not have the role "
            f"{BACKUP}: core modules only",
            module,
        )
    if job.role != RUNTIME and not (job.command and job.workflow == COMMAND_WORKFLOW):
        raise refused(
            f"Module {module.name}: the job {job.id} has the role {job.role}, so it must be "
            "declared with prune() or command_job(): the prune worker only runs commands",
            module,
        )
    for name in dict.fromkeys(filter(None, (job.command, job.id))):
        if name in taken:  # else the order of loading would decide which role it has
            raise refused(
                f"Module {module.name}: the job {name} is already declared by {taken[name].name}",
                module,
                taken[name],
            )
        taken[name] = module


def declared() -> list[ScheduledJob]:
    """The jobs of every loaded module, in dependency order. A wrong declaration stops the start
    (`base/runner/apps.py`) and names the module."""
    jobs: list[ScheduledJob] = []
    taken: dict[str, Any] = {}  # id or command -> the module that declared it
    for module in settings.SHISO_MODULES:
        name = f"{module.name}.schedules"
        if find_spec(name) is not None:
            try:
                schedules = list(import_module(name).SCHEDULES)
            except Exception as exc:
                raise refused(
                    f"Module {module.name}: schedules.py cannot be used: {exc}", module
                ) from exc
            for job in schedules:
                _check(module, job, taken)
                jobs.append(replace(job, owner_module=module.name))
    return jobs


def prune_jobs() -> list[ScheduledJob]:
    """Every job that runs a command: the prunes, and those of `command_job`."""
    return [job for job in declared() if job.command]
