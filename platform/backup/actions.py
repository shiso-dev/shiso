""" "Backup" as an operation: one job on the server for each database of an environment, one after
the other. SHISO only starts a job that the server's administrator allowed; which database, files
and folder it may use is written there, never in the task."""

import re
from datetime import timedelta
from typing import Any

from django.core.exceptions import ValidationError
from django.db.models import F, Q, QuerySet

from backup import answers, texts
from backup.models import Backup
from backup.permission_keys import TRIGGER_BACKUP
from base.accounts.models import User
from base.tenancy.models import Environment
from discovery.models import Resource
from fleet.agents.models import Agent
from fleet.operations.actions import Action
from fleet.operations.services import TERMINAL
from fleet.service_control.planning import NAMES

TAKE = "backup.backup.take"
# The job ends itself after 6 hours, systemd after 5 minutes more, and it has a minute to stop.
LONGEST = timedelta(hours=6, minutes=5) + timedelta(minutes=1) + timedelta(minutes=5)
GAP = timedelta(minutes=5)
CLOCKS = timedelta(days=1)  # how far a server's clock may be from SHISO's
DATABASE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{1,62}", re.ASCII)  # Odoo's rule, and the agent's


def _validate(arguments: Any) -> dict[str, Any]:
    if arguments != {} or not isinstance(arguments, dict):
        raise ValidationError({"arguments": ["Expected {}."]})
    return {}


def _refuse(text: str) -> ValidationError:
    return ValidationError({"targets": [text]})


def databases(environment_id: int) -> QuerySet[Resource]:
    return Resource.objects.filter(
        kind=Resource.Kind.DATABASE, state=Resource.State.ADOPTED, environment=environment_id
    ).order_by("pk")


def service_of(database: Resource) -> Resource | None:
    """The Odoo service that used the database when it was last scanned. Of several always the same
    one: the job on the server belongs to one service."""
    return (
        Resource.objects.filter(
            kind=Resource.Kind.RUNTIME,
            state=Resource.State.ADOPTED,
            relations_out__kind="serves",
            relations_out__target=database,
            relations_out__last_scan=F("last_scan"),
        )
        .order_by("pk")
        .first()
    )


def checked_service(environment_id: int, database: Resource) -> Resource:
    """Refusals name no service: it may be another client's. The names that pass end up in a command
    for root, so they are nothing but names. The environment is asked for once more, of the service:
    the database can have moved since it was read."""
    service = service_of(database)
    if service is None:
        raise _refuse(texts.NO_SERVICE)
    if service.flavor != "systemd":
        raise _refuse(texts.NOT_SYSTEMD)
    environments, doubt = service.judged()
    if doubt or environment_id not in environments:
        raise _refuse(texts.UNCERTAIN)
    clients = (
        Environment.objects.filter(pk__in=[e for e in environments if e])
        .values("client")
        .distinct()
    )
    if clients.count() > 1:
        raise _refuse(texts.SHARED)
    unit = service.attributes.get("unit")
    if (
        not isinstance(unit, str)
        or not NAMES["unit"].fullmatch(unit)
        or not DATABASE.fullmatch(database.name)
        or ".." in unit + database.name
    ):
        raise _refuse(texts.BAD_NAME)
    return service


def clock_is_off(host_id: int) -> bool:
    """As the agent measured it last. SHISO would refuse the backup in the end, after hours, and
    the job would have deleted the older one."""
    most = CLOCKS // timedelta(milliseconds=1)
    agents = Agent.objects.filter(host=host_id, revoked_at__isnull=True)
    return agents.exclude(clock_skew_ms__range=(-most, most)).exists()


def job_name(environment_id: int, database_id: int) -> str:
    return f"e{environment_id}-d{database_id}"


def command(environment_id: int, database_id: int) -> str:
    """What the server's administrator types to allow the job; "" when it cannot be said, also when
    the database belongs to another environment by now."""
    database = databases(environment_id).filter(pk=database_id).first()
    if database is None:
        return ""
    try:
        service = checked_service(environment_id, database)
    except ValidationError:
        return ""
    name = job_name(environment_id, database.pk)
    return (
        f"sudo shiso-agent job allow backup --name {name} --environment {environment_id} "
        f"--unit {service.attributes['unit']} --database {database.name} "
        f"--folder /var/backups/shiso/{name}"
    )


def ended(environment_id: int, database_id: int) -> QuerySet[Backup]:
    """The backups of one database whose operation is over, the last one that started first. A plan
    may only look at these: it is made again before each step, and must come out the same."""
    over = Q(operation=None) | Q(operation__state__in=TERMINAL)
    rows = Backup.objects.filter(over, environment=environment_id, database=database_id)
    return rows.filter(started_at__isnull=False).order_by("-started_at")


def to_remove(environment_id: int, database_id: int) -> str:
    """The backup that stood in the way last time, if SHISO was never told about it. It has no hash
    of that one and could never send it."""
    last = ended(environment_id, database_id).exclude(run="").first()  # else it was no look
    if last is None or not last.unsent:
        return ""
    known = Backup.objects.filter(environment=environment_id, name=last.unsent).exists()
    return "" if known else last.unsent


def resource_of(service: Resource) -> str:
    return f"service:{service.host_id}.{service.attributes['unit']}"


def _step(number: int, environment_id: int, database: Resource) -> dict[str, Any]:
    service = checked_service(environment_id, database)
    if clock_is_off(service.host_id):
        raise _refuse(texts.CLOCK)
    args = {"unit": f"shiso-job-backup-{job_name(environment_id, database.pk)}.service"}
    if remove := to_remove(environment_id, database.pk):
        args["remove"] = remove
    return {
        "effect": "agent_task",
        "step_id": f"step-{number}",
        "task_type": "core.backup.start",
        "args": args,
        "resource": resource_of(service),
        "host_id": service.host_id,
        "database": database.pk,
        "database_name": database.name,
        "watch": {
            "task_type": "core.backup.status",
            "longest_seconds": int(LONGEST.total_seconds()),
            "gap_seconds": int(GAP.total_seconds()),
        },
    }


def _plan(
    targets: list[dict[str, Any]], arguments: dict[str, Any], viewer: User
) -> list[dict[str, Any]]:
    if len(targets) != 1:
        raise _refuse("Give exactly one environment.")
    environment_id = targets[0]["id"]
    found = list(databases(environment_id))
    if not found:
        raise _refuse(texts.NO_DATABASE)
    return [_step(n, environment_id, database) for n, database in enumerate(found, start=1)]


def _rows(effects: list[dict[str, Any]], viewer: User) -> list[dict[str, Any]]:
    return [
        {
            "what": f"Back up the database {effect.get('database_name', '')}",
            "file": "",
            "before": "",
            "after": "",
        }
        for effect in effects
    ]


def _memory(operation: Any) -> int:
    from backup import services  # it needs this module

    return services.JOB_MEMORY_MB


ACTION = Action(
    title="Backup",
    version=1,
    validate=_validate,
    plan=_plan,
    requires_approval=False,  # it changes nothing in Odoo
    target_types=frozenset({"environment"}),
    capability=TRIGGER_BACKUP,
    runs_plan=True,
    cancel_task="core.backup.cancel",
    check_answer=answers.checked,
    job_memory=_memory,
    refusal=texts.REFUSAL,
    rows=_rows,
)
