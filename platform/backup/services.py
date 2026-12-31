"""The backups that follow from an operation. `extensions.py` calls `follow` each time a backup
operation was saved, `start_given` when its start is given out and `hear` with each word of an agent
about one; nothing else writes a backup."""

from datetime import timedelta
from typing import Any

from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef, Q, QuerySet, Value
from django.db.models.functions import Concat
from django.utils import timezone

from backup import actions, answers, send
from backup.models import Backup, BackupCopy
from base.audit import services as audit
from base.backup_storage.models import Destination
from base.configuration.values import settings_value
from base.tenancy.models import Client, Environment
from discovery.capabilities import effective_value
from discovery.models import Resource
from fleet.agents import job_watch, steps
from fleet.agents.job_answers import ASK, REFUSED
from fleet.agents.models import AgentTask, AgentTaskResult
from fleet.agents.tasks import issue_task
from fleet.operations import services as operations
from fleet.operations.models import Operation

JOB_MEMORY_MB = 2048  # of one job; the unit on the server allows no more than that

S = Backup.State
OS = Operation.State
# A copy in one of these may lie on its destination.
HOLDS_IT = (BackupCopy.State.STORED, BackupCopy.State.SENDING, BackupCopy.State.UNHEARD)
UNDER_WAY = (OS.RUNNING, OS.CANCELING)
ENDS = (AgentTask.State.SUCCEEDED, AgentTask.State.FAILED, AgentTask.State.REJECTED)
# The job may have ended well all the same: the start or the end was not heard, or the server lost
# the job's last word.
UNKNOWN_END = ("no_end", "answer_not_readable", "ended_without_result")
# A start that the engine asks a person about; with the second the server knows of later operations.
UNSURE_START = ("interrupted", "stale_fence")
LOOK = f".before.{ASK}-1"  # the step id of the question about runs in between ends so


def follow(operation: Operation) -> None:
    """Bring the operation's backups up to its state, in the transaction that saved it."""
    if operation.state == OS.RUNNING and not Backup.objects.filter(operation=operation).exists():
        _begin(operation)
    _take_results(operation)
    if operation.state in operations.TERMINAL or operation.state == OS.NEEDS_ATTENTION:
        for row in Backup.objects.select_for_update().filter(operation=operation, state=S.RUNNING):
            _close(operation, row)


def _close(operation: Operation, row: Backup) -> None:
    """The operation stopped, and the end of this backup is not written down."""
    heard = job_watch.end_of(operation, row.step_id) if row.run else None
    if heard:
        if not _write_end(row, heard.verdict.output):
            _fail(row, "answer_not_readable")
    elif error := _why_open(operation, row):
        _fail(row, error)
    else:
        _judge(row)
    _find_foreign(operation, row)


def _begin(operation: Operation) -> None:
    """The names from the last scan count only while the database and its service are what they were
    in the plan: by now they can be another client's."""
    environment = Environment.objects.select_related("project", "client").get(
        pk=operation.targets[0]["id"]
    )
    for effect in steps.planned(operation):
        database = actions.databases(environment.pk).filter(pk=effect["database"]).first()
        service = _planned_service(environment.pk, database, effect) if database else None
        Backup.objects.create(
            environment=environment,
            environment_name=environment.name,
            project_name=environment.project.name,
            client_name=environment.client.name,
            database=database,
            database_name=effect["database_name"],
            **_runs(service),
            operation=operation,
            step_id=effect["step_id"],
        )


def _runs(service: Resource | None) -> dict[str, str]:
    """The Odoo that the backup is of, for its row."""
    if service is None:
        return {"odoo_version": "", "release": ""}
    return {
        "odoo_version": effective_value(service, "version")[:20],
        "release": str(service.attributes.get("addons_path") or "")[:500],
    }


def _planned_service(
    environment_id: int, database: Resource, effect: dict[str, Any]
) -> Resource | None:
    try:
        service = actions.checked_service(environment_id, database)
    except ValidationError:
        return None
    return service if actions.resource_of(service) == effect["resource"] else None


def start_given(task: AgentTask) -> None:
    """The agent may fetch the start from now on. Nobody else has the service, so what started
    earlier also ran earlier."""
    row = Backup.objects.filter(operation=task.operation_id, step_id=task.step_id).first()
    if row is None:
        return
    # The plan was checked a moment ago, so its database is this environment's, also when it was
    # away while the row was made.
    effect = next(e for e in steps.planned(task.operation) if e["step_id"] == task.step_id)
    again = row.started_at is not None  # an older agent refused it with the memory in it
    row.database_id = effect["database"]
    row.started_at = timezone.now()
    # read again: the operation may have waited for hours since the row was made
    environment_id = task.operation.targets[0]["id"]
    database = actions.databases(environment_id).filter(pk=effect["database"]).first()
    service = _planned_service(environment_id, database, effect) if database else None
    for field, value in _runs(service).items() if service else ():
        setattr(row, field, value)
    row.save(update_fields=["database", "started_at", "odoo_version", "release"])
    if again:
        return
    _look_back(task, row)
    if remove := task.args.get("remove"):
        _record(task.operation, row, "backup.removal_ordered", backup=remove)


def _record(operation: Operation, row: Backup, event: str, **detail: str) -> None:
    """In the history of the operation, under the client whose backup it is."""
    client = Client(pk=row.environment.client_id) if row.environment else None
    detail["database"] = row.database_name
    audit.record(None, event, operation, client=client, detail=detail)


def _of_database(row: Backup) -> QuerySet[Backup]:
    if row.environment_id is None or row.database_id is None:
        return Backup.objects.none()
    return Backup.objects.filter(environment=row.environment_id, database=row.database_id)


def _look_back(start: AgentTask, row: Backup) -> None:
    """Ask whether the job ran since the last run that SHISO knows. Asked with the start and not
    earlier: the backup of the database before it can take hours. The answer is no condition of the
    backup, so this is a question beside the plan and not one of its steps."""
    never_ran = Q(run="", foreign_run="", state=S.FAILED) & ~Q(error__in=UNKNOWN_END)
    before = _of_database(row).filter(started_at__lt=row.started_at).exclude(never_ran)
    last = before.order_by("-started_at").first()
    if last is None:
        return
    # without either, its start got lost: the next run may be that one
    run, cursor = last.foreign_run or last.run, last.foreign_cursor or last.cursor
    if not run or not cursor:
        return
    try:
        issue_task(
            agent=start.agent, operation=start.operation, step_id=f"{row.step_id}{LOOK}",
            type="core.backup.status", type_version=1, fencing_generation=0,
            args={"unit": start.args["unit"], "invocation_id": run, "cursor": cursor},
            resource=f"host:{start.agent.host_id}", authority_ref=start.authority_ref,
            ttl=steps.task_ttl(),
        )  # fmt: skip
    except ValidationError:  # as a question without an answer (`_unanswered`)
        return


def _unanswered() -> Q:
    """Runs that ended, and nobody knows whether another one came before them: the question was not
    asked, or has no answer that can be read. One that never ran leaves it to the next question."""
    answer = AgentTaskResult.objects.filter(
        ~Q(output__contains={"error": REFUSED}),
        task__operation=OuterRef("operation"),
        task__step_id=Concat(OuterRef("step_id"), Value(LOOK)),
        state=AgentTask.State.SUCCEEDED,
        output__has_key="invocation_id",
    )
    # the answers are deleted with the operation; until then the doubt was written down
    ended = Q(operation__isnull=False) & ~Q(state=S.RUNNING) & ~Q(run="")
    return ended & ~Q(Exists(answer))


def _take_results(operation: Operation) -> None:
    """The end of each job, once. The answers were checked before they were stored
    (`answers.checked`); one that still cannot be written down stops the operation for a person,
    instead of letting it end well."""
    result = operation.result or {}
    several = "steps" in result
    for row in Backup.objects.select_for_update().filter(operation=operation, state=S.RUNNING):
        found = result.get("steps", {}).get(row.step_id) if several else result or None
        if found and not _write_end(row, found["output"]):
            raise ValidationError(answers.NOT_READABLE)


def _write_end(row: Backup, output: Any, *, doubt: bool = False) -> bool:
    """False when it is no end, has a time that cannot be, or names a backup that SHISO knows
    already: that is an old one."""
    fields = answers.end(answers.said(output))
    if fields is None:
        return False
    if "error" in fields:
        row.unsent = fields["unsent"]
        _fail(row, fields["error"])
        return True
    earliest, latest = row.created_at - actions.CLOCKS, timezone.now() + actions.CLOCKS
    if not earliest <= fields["data_as_of"] <= latest:
        return False
    if Backup.objects.filter(environment=row.environment_id, name=fields["name"]).exists():
        return False
    # heard of so late that a run after it was told to delete it, as one that SHISO does not know
    away = _ordered_away(row, fields["name"])
    _capture(row, fields | answers.subscription(output), doubt or away)
    return True


def _ordered_away(row: Backup, name: str) -> bool:
    return AgentTask.objects.filter(
        operation__in=_of_database(row).values("operation"), type="core.backup.start",
        args__remove=name, last_offered_at__isnull=False,
    ).exists()  # fmt: skip


def _capture(row: Backup, fields: dict[str, Any], doubt: bool) -> None:
    for key, value in fields.items():
        setattr(row, key, value)
    row.received_at = timezone.now()
    row.state = S.UNSURE if doubt or _long_ago(row) else S.CAPTURED
    row.error, row.expires_at = "", None  # of one whose end was lost
    row.save()
    _judge(row)
    if row.state in (S.CAPTURED, S.UNSURE):
        send.wait_for_copies(row)


def _long_ago(row: Backup) -> bool:
    """So long that the rows of failed runs after it can be gone (`prune_expired_rows`)."""
    kept = timedelta(days=int(settings_value("base.token_retention_days")))
    return row.started_at is not None and timezone.now() - row.started_at > kept


def _fail(row: Backup, error: str) -> None:
    row.state, row.error = S.FAILED, error
    row.received_at = row.expires_at = timezone.now()  # nothing stands behind it
    row.save()
    _judge(row)


def _judge(row: Backup) -> None:
    """What the later runs left of the finished backups of this database. Stored, as the rows of
    failed runs are pruned; one with a copy elsewhere (usable) stays, and one with a copy that is or
    may be there, or was: its row is the only record of it."""
    if row.database_id is None:
        return
    _one_at_a_time(row.database_id)
    same = _of_database(row)
    finished = same.select_for_update().filter(state__in=(S.CAPTURED, S.UNSURE))
    for old in finished.order_by("pk"):
        there = _on_server(old, same)
        if there == S.EXPIRED and not old.copies.filter(state__in=HOLDS_IT).exists():
            # seen once and waiting: a missing one that is being sent again
            gone = (BackupCopy.State.MISSING, BackupCopy.State.WAITING)
            missing = old.copies.filter(state__in=gone, seen_at__isnull=False)
            if copy := missing.select_related("destination").order_by("pk").first():
                _lose(old, copy.destination)
            else:
                same.filter(pk=old.pk).update(state=S.EXPIRED, expires_at=timezone.now())
        elif there != S.CAPTURED:
            same.filter(pk=old.pk).update(state=S.UNSURE)


def _one_at_a_time(database_id: int) -> None:
    """Of two that end together, neither would see the other."""
    Resource.objects.select_for_update(no_key=True).filter(pk=database_id).first()


def _on_server(old: Backup, same: QuerySet[Backup]) -> str:
    """What the server still has of this finished backup: CAPTURED it is there, UNSURE it may be
    deleted, EXPIRED a later run replaced it. As the job does after its last word: a complete one
    takes the place of all older ones, another only of those that are not complete either."""
    # the job may have ended well, or somebody ran it by hand
    unheard = Q(state=S.RUNNING, operation__state=OS.NEEDS_ATTENTION)
    unknown = unheard | Q(error__in=UNKNOWN_END) | ~Q(foreign_run="") | _unanswered()
    later = same.filter(started_at__gt=old.started_at)
    if old.complete:
        replaced, may_be = later.filter(complete=True), later.filter(unknown)
    else:  # each run deletes it first when it needs the room
        replaced = later.filter(complete__isnull=False)
        may_be = later.filter(unknown | ~Q(run=""))
    if replaced.exists():
        return S.EXPIRED
    return S.UNSURE if old.foreign_run or may_be.exists() else S.CAPTURED


def left_without(copy: BackupCopy) -> None:
    """The storage does not hold `copy`. When no copy is stored any more, its backup says what the
    server still has."""
    row = Backup.objects.get(pk=copy.backup_id)
    if row.database_id is not None:
        _one_at_a_time(row.database_id)
    row = Backup.objects.select_for_update().get(pk=row.pk)
    stored = row.copies.filter(state=BackupCopy.State.STORED)
    # on S3 a copy that SHISO never saw is only its server's word
    if stored.exclude(seen_at=None, destination__kind="s3").exists():
        return
    # without its environment or its database nothing tells what later runs did
    unknown = row.environment_id is None or row.database_id is None
    if row.state != S.USABLE and not unknown:
        _judge(row)
        return
    if row.state not in (S.USABLE, S.CAPTURED):
        return
    there = S.UNSURE if unknown else _on_server(row, _of_database(row))
    if there == S.EXPIRED and not row.copies.filter(state__in=HOLDS_IT).exists():
        _lose(row, copy.destination)
        return
    # never "on its server" without proof: what was in doubt before it was usable is not kept
    proven = there == S.CAPTURED and not _long_ago(row) and not _ordered_away(row, row.name)
    row.state = S.CAPTURED if proven else S.UNSURE
    row.save(update_fields=["state"])


def _lose(row: Backup, destination: Destination) -> None:
    Backup.objects.filter(pk=row.pk).update(state=S.LOST, expires_at=None)
    say(row, "backup.lost", destination)


def say(row: Backup, event: str, destination: Destination, **detail: str) -> None:
    """In the history, about a backup and one of its destinations."""
    client = Client(pk=row.environment.client_id) if row.environment else None
    detail |= {"backup": row.name, "database": row.database_name, "destination": destination.name}
    audit.record(None, event, row, client=client, detail=detail)


def _start_of(operation: Operation, row: Backup) -> tuple[str, dict[str, Any], str]:
    """What became of the start, with the agent's answer and error: "not given", "unknown" (the job
    may run, and nobody heard which run it is), "failed", "started" or "already_running"."""
    task = AgentTask.objects.filter(operation=operation, step_id=row.step_id).first()
    if task is None or task.last_offered_at is None:
        return "not given", {}, ""
    result = task.results.filter(state__in=ENDS).first()
    output = answers.said(result.output) if result else {}
    if result is None or output.get("may_run") or result.error_code in UNSURE_START:
        return "unknown", output, ""
    if result.state != AgentTask.State.SUCCEEDED:
        return "failed", output, result.error_code
    if answers.run_of(output):
        for word in ("started", "already_running"):
            if output.get("result") == word:
                return word, output, ""
    return "unknown", output, ""


def _why_open(operation: Operation, row: Backup) -> str:
    """Why a backup has no end although its operation stopped; "" while a person has to look."""
    start, output, error_code = _start_of(operation, row)
    if start == "not given":
        if operation.state == OS.CANCELED:
            return "cancelled"
        if row.database and actions.clock_is_off(row.database.host_id):
            return "clock_off"
        return "not_started" if row.started_at or row.step_id == "step-1" else "not_run"
    if start == "failed":
        return answers.start_failure(output, error_code)
    if start == "already_running":
        return "other_run_on"
    return "" if operation.state == OS.NEEDS_ATTENTION else "no_end"


def hear(result: AgentTaskResult) -> None:
    """A word of the agent: which run ours is, how far it was read, and runs that are not ours."""
    task = result.task
    step_id = task.step_id.partition(".")[0]
    if result.state not in ENDS:
        return
    row = (
        Backup.objects.select_for_update(of=("self",))
        .filter(operation=task.operation_id, step_id=step_id)
        .first()
    )
    if row is None:
        return
    output = answers.said(result.output)
    if result.state == AgentTask.State.SUCCEEDED and (run := answers.run_of(output)):
        if task.step_id == step_id and output.get("result") == "started" and not row.run:
            row.run, row.cursor = run
        elif run[0] == row.run:
            row.cursor = run[1]
        row.save(update_fields=["run", "cursor"])
        _bring_end(row, run[0], output)
    if task.step_id == step_id or "other_run" in output:
        _find_foreign(task.operation, row)


def _bring_end(row: Backup, run: str, output: dict[str, Any]) -> None:
    """A finished backup whose end was lost, or is heard after its operation was closed. A failure
    stays as it is: what it says about a waiting backup would change the plan of the operation that
    is on."""
    fields = answers.end(output)
    lost = _of_database(row).filter(run=run, state=S.FAILED, error__in=UNKNOWN_END)
    if fields and "error" not in fields and (found := lost.select_for_update().first()):
        _write_end(found, output, doubt="other_run" in output)


def _find_foreign(operation: Operation, row: Backup) -> None:
    """Runs of the job that SHISO did not start, each at the backup that it came after. Only once no
    run can be its own any more."""
    start, answer, _ = _start_of(operation, row)
    if start == "unknown" or (start == "not given" and operation.state in UNDER_WAY):
        return
    same, found = _of_database(row), []
    if start == "already_running":
        found.append((row, answers.run_of(answer)))
    asked = AgentTaskResult.objects.filter(
        task__operation=operation, task__step_id__startswith=f"{row.step_id}.",
        state=AgentTask.State.SUCCEEDED, output__has_key="other_run",
    ).select_related("task")  # fmt: skip
    for said in asked.order_by("received_at", "pk"):
        about = said.task.args.get("invocation_id")
        after = same.filter(Q(run=about) | Q(foreign_run=about)).order_by("-started_at").first()
        other = answers.run_of(answers.said(said.output), "other_run", "other_cursor")
        found.append((after or row, other))
    for after, other in found:
        if other is None or same.filter(Q(run=other[0]) | Q(foreign_run=other[0])).exists():
            continue
        after.foreign_run, after.foreign_cursor = other
        after.foreign_at = timezone.now()
        after.save(update_fields=["foreign_run", "foreign_cursor", "foreign_at"])
        _judge(after)
        server = row.database.host.name if row.database else ""
        _record(operation, row, "backup.not_started_by_shiso", server=server)


def memory_of(row: Backup) -> int:
    """How many MB the job of this backup had, as its start said; 0 when nobody can say. The number
    is the agent's, so it counts only where it can be right."""
    said = AgentTaskResult.objects.filter(
        task__operation=row.operation_id, task__step_id=row.step_id,
        state=AgentTask.State.SUCCEEDED,
    ).first()  # fmt: skip
    memory = answers.said(said.output).get("memory_mb") if said and row.operation_id else None
    return memory if type(memory) is int and 0 < memory < 2**20 else 0
