"""Sending a finished backup to a destination as an operation, one for each backup and destination:
the transfer job of the environment encrypts it into its store, reads it back and compares. The
operation holds only the server's turn for jobs, so Odoo can be restarted while it runs, and a
failure stays with its copy, which can be tried again with the same operation."""

import logging
import re
from datetime import timedelta
from typing import Any
from uuid import uuid4

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import CommandError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from backup import actions, answers, operations, stores, texts
from backup.models import Backup, BackupCopy, Repository
from backup.permission_keys import TRIGGER_BACKUP
from base.accounts.models import User
from base.backup_storage import keys
from base.backup_storage.models import Destination
from base.backup_storage.services import destinations_for
from base.configuration.values import UnreadableValue, settings_value
from base.tenancy.models import Environment
from discovery.resolve import hosts_for_environment
from fleet.agents import job_watch, tools
from fleet.agents.job_answers import fits
from fleet.agents.models import AgentTask, Host
from fleet.operations import leases, services
from fleet.operations.actions import Action
from fleet.operations.models import Operation

SEND = "backup.backup.send"
LIMIT = "backup.upload_limit"
START, ASK, CANCEL = "core.transfer.send", "core.transfer.status", "core.transfer.cancel"
# The job ends itself after 12 hours, its unit 5 minutes later, and it has a while to stop.
LONGEST = timedelta(hours=12, minutes=10)
NOT_IN_STORAGE = "not_in_storage"  # SHISO's own look, never a server's word
ERRORS = frozenset(texts.SEND_ERRORS) - {NOT_IN_STORAGE}
SENT_AGAIN = frozenset({"restic_missing", NOT_IN_STORAGE})
SNAPSHOT = re.compile(r"[0-9a-f]{64}", re.ASCII)
logger = logging.getLogger(__name__)

S = BackupCopy.State
OS = Operation.State
# The pauses before a copy is sent again by itself: its server may not have restic yet.
RETRY_PAUSES = tuple(timedelta(minutes=n) for n in (1, 5, 15, 60, 240))
SENDABLE = (Backup.State.CAPTURED, Backup.State.UNSURE, Backup.State.USABLE)


def _validate(arguments: Any) -> dict[str, Any]:
    names = {"backup", "destination"}
    ok = isinstance(arguments, dict) and set(arguments) == names
    if not ok or not all(type(arguments[n]) is int and arguments[n] > 0 for n in names):
        raise ValidationError({"arguments": ['Expected {"backup", "destination"}: numbers.']})
    return dict(arguments)


def _refuse(text: str) -> ValidationError:
    return ValidationError({"targets": [text]})


def _store(environment: Environment, destination: Destination) -> Repository | None:
    """The store a send goes to now, once its password is there."""
    if (key := keys.key_for_new_store()) is None:
        return None
    return (
        Repository.objects.filter(
            environment=environment, destination=destination, key=key.fingerprint,
            period=stores.period(destination, timezone.now()),
            ready_at__isnull=False, expires_at=None, closed_at=None,
        ).first()
    )  # fmt: skip


def server_of(environment: Environment) -> Host | None:
    """Whose own upload speed counts for this environment. None while it runs on no server, or on
    several: then the server level is skipped."""
    found = hosts_for_environment(environment.pk)
    return found[0] if len(found) == 1 else None


def _plan(
    targets: list[dict[str, Any]], arguments: dict[str, Any], viewer: User
) -> list[dict[str, Any]]:
    """Everything is of the one environment: its backup, its store on a destination it may use. A
    store is new only while nothing was ever stored in it."""
    if len(targets) != 1:
        raise _refuse("Give exactly one environment.")
    environment = Environment.objects.get(pk=targets[0]["id"])
    backup = Backup.objects.filter(
        pk=arguments["backup"], environment=environment, state__in=SENDABLE
    ).first()
    if (
        backup is None
        or backup.database is None
        or backup.database.environment_id != environment.pk
    ):
        raise _refuse(texts.NOT_SENDABLE)
    destination = destinations_for(environment).filter(pk=arguments["destination"]).first()
    if destination is None or destination.kind not in operations.KINDS:
        raise _refuse(operations.MISSING)
    if (store := _store(environment, destination)) is None:
        raise _refuse(texts.NOT_READY)
    job = actions.job_name(environment.pk, backup.database.pk)
    args: dict[str, Any] = {
        "unit": f"shiso-job-transfer-e{environment.pk}.service",
        "kind": destination.kind,
        "backup_unit": f"shiso-job-backup-{job}.service",
        "backup": backup.name,
        "manifest": backup.manifest_sha256,
        "store": store.path,
    }
    if destination.kind == "local":
        args["folder"] = destination.folder
    if store.stored_at is None:
        args["new"] = True
    host = backup.database.host_id
    return [
        {
            "effect": "agent_task",
            "step_id": "step-1",
            "task_type": START,
            "args": args,
            "resource": f"{leases.TURN}{host}",
            "host_id": host,
            "destination": destination.pk,
            "store": store.pk,
            "place": operations.place_hash(destination),
            "watch": {"task_type": ASK, "longest_seconds": int(LONGEST.total_seconds()),
                      "gap_seconds": int(actions.GAP.total_seconds())},
        }
    ]  # fmt: skip


def _start_args(operation: Any) -> dict[str, Any]:
    """The upload speed as it is when the send starts: no part of the plan, so a send that waits
    for its turn does not fail when somebody changes it."""
    environment = Environment.objects.get(pk=operation.targets[0]["id"])
    try:
        limit = settings_value(LIMIT, environment)
    except UnreadableValue as exc:
        raise ValidationError(str(exc)) from None
    return {"limit_kbs": limit} if limit else {}


def _secrets(operation: Any, task: Any) -> dict[str, str]:
    """The password of this copy's store and, for S3, the storage's login, while the person still
    holds the permission and the destination is what the plan saw. {} else."""
    step = services.latest_effects(operation)[0]
    if task.type != START:
        return {}
    environment = Environment.objects.get(pk=operation.targets[0]["id"])
    destination = destinations_for(environment).filter(pk=step["destination"]).first()
    if (
        destination is None
        or operations.place_hash(destination) != step["place"]
        or not services.holds_capability(
            operation.principal, TRIGGER_BACKUP, SEND, operation.targets
        )
    ):
        return {}
    login: dict[str, str] = {}
    if destination.kind == "s3":
        if not (secret := destination.read_secret()):
            return {}
        login = operations.storage_values(destination, secret)
    try:
        return {"STORE_PASSWORD": stores.password_of(environment, step["store"]), **login}
    except stores.NoStore:
        return {}


def _answer(output: dict[str, Any]) -> dict[str, Any]:
    """Fixed words only; and nothing is done without the snapshot that was read back."""
    kept = operations.kept_answer(output, ERRORS)
    if kept["state"] == "done":
        if not fits(SNAPSHOT, output.get("snapshot")):
            raise ValidationError(answers.NOT_READABLE)
        kept["snapshot"] = output["snapshot"]
    return kept


def _rows(effects: list[dict[str, Any]], viewer: User) -> list[dict[str, Any]]:
    return [
        {
            "what": "Send the backup to storage",
            "file": "",
            "before": "",
            "after": "Encrypted, stored, read back and compared",
        }
        for _ in effects
    ]


ACTION = Action(
    title="Send backup",
    version=1,
    validate=_validate,
    plan=_plan,
    requires_approval=False,  # it changes nothing in Odoo
    target_types=frozenset({"environment"}),
    capability=TRIGGER_BACKUP,
    refusal=texts.REFUSAL,
    runs_plan=True,
    cancel_task=CANCEL,
    check_answer=_answer,
    secrets=_secrets,
    start_args=_start_args,
    rows=_rows,
)


def wait_for_copies(backup: Backup) -> None:
    """A backup has finished: a copy waits for each destination of its environment. Only rows are
    written here, so nothing about sending can undo the backup's end."""
    if backup.environment is None:
        return
    for destination in destinations_for(backup.environment).filter(kind__in=operations.KINDS):
        BackupCopy.objects.get_or_create(backup=backup, destination=destination)


def send_copies() -> int:
    """Start what waits and can start: its store is made first, and its password by another
    process. Returns how many were started; after all of them, raises when one broke."""
    started, broken = 0, []
    due = Q(retry_at=None) | Q(retry_at__lte=timezone.now())
    waiting = BackupCopy.objects.filter(due, state=S.WAITING, operation=None)
    for copy in waiting.select_related("backup__environment", "destination").order_by("pk"):
        try:
            started += _send(copy)
        except Exception:  # one copy never stops the ones after it; it waits for the next run
            logger.exception("copy %s could not be sent", copy.pk)
            broken.append(str(copy.pk))
    if broken:  # a run that is no good one: it is recorded, and the alert about the job sees it
        raise CommandError(f"not sent, because of an error: copies {', '.join(broken)}")
    return started


def _send(copy: BackupCopy) -> bool:
    backup, environment = copy.backup, copy.backup.environment
    if environment is None or backup.state not in SENDABLE or backup.operation is None:
        _fail(copy, "not_started")
        return False
    if tools.problem("restic"):
        return False  # no restic yet: it waits, and the backup stays on its server
    try:
        if stores.store_for(environment, copy.destination) is None:
            return False  # no recovery key yet
        if _store(environment, copy.destination) is None:
            return False  # no password yet
        if _under_way(copy):
            return False
        services.create_operation(
            backup.operation.principal, action_type=SEND, action_version=1,
            arguments={"backup": backup.pk, "destination": copy.destination_id},
            targets=[{"type": "environment", "id": environment.pk}],
            idempotency_key=f"copy:{copy.pk}:{uuid4()}",  # no request of a person can hold it
        )  # fmt: skip
    except (ValidationError, PermissionDenied):
        if _under_way(copy):
            return False  # a person was quicker: this one waits for its turn
        # only one that still waits: another run may have started it, and then `_link` refuses
        with transaction.atomic():
            rows = BackupCopy.objects.select_for_update()
            if rows.filter(pk=copy.pk, state=S.WAITING, operation=None).first():
                _fail(copy, "not_started")
        return False
    return True


def _under_way(copy: BackupCopy) -> bool:
    """Another copy of this environment is being sent there: a store has one writer."""
    others = BackupCopy.objects.exclude(pk=copy.pk).filter(
        destination=copy.destination_id, backup__environment=copy.backup.environment_id,
        operation__isnull=False,
    )  # fmt: skip
    return (
        others.exclude(operation__state__in=services.TERMINAL)
        .filter(state__in=(S.WAITING, S.SENDING, S.UNHEARD))
        .exists()
    )


def _judge_again(copy: BackupCopy) -> None:
    """A copy that will not arrive keeps a replaced backup no longer."""
    from backup import services as backups  # it imports this module

    backups._judge(copy.backup)


@transaction.atomic
def _fail(copy: BackupCopy, error: str, code: str = "") -> None:
    """A send that will not arrive. A copy that SHISO saw once was missing before it, and is again:
    its row is the record of the snapshot."""
    if _was_seen(copy):
        copy.state, copy.error, copy.code = S.MISSING, "", ""
    else:
        copy.state, copy.error, copy.code = S.FAILED, error, code
    copy.save(update_fields=["state", "error", "code"])
    _judge_again(copy)


def _was_seen(copy: BackupCopy) -> bool:
    return bool(copy.snapshot and copy.seen_at)


def _ended(copy: BackupCopy, error: str, code: str) -> None:
    """A server without restic gets it by itself, and what the storage does not hold is sent once
    more: such a copy waits and is sent by a new operation. So is one whose store was closed before
    its job asked for the password: the next operation takes the next store."""
    closed = error == "no_secrets" and _store_closed(copy)
    if not (error in SENT_AGAIN or closed) or copy.retries >= len(RETRY_PAUSES):
        _fail(copy, error, code)
        return
    copy.state, copy.error, copy.code, copy.operation = S.WAITING, error, code, None
    copy.retry_at = timezone.now() + RETRY_PAUSES[copy.retries]
    copy.retries += 1
    copy.save(update_fields=["state", "error", "code", "operation", "retry_at", "retries"])


def _store_closed(copy: BackupCopy) -> bool:
    """Whether the store that this send was planned for is closed: a copy that was seen keeps its
    old one until the send succeeds."""
    assert copy.operation is not None  # only a send's own end says `no_secrets`
    planned = services.latest_effects(copy.operation)[0]["store"]
    return Repository.objects.filter(pk=planned, closed_at__isnull=False).exists()


def start_given(task: AgentTask) -> None:
    """The job's start is made: only now is the copy being sent, not while it waits for its turn."""
    BackupCopy.objects.filter(operation=task.operation_id, state=S.WAITING).update(state=S.SENDING)


@transaction.atomic
def follow(operation: Operation) -> None:
    """Bring the copy up to its operation's state, in the transaction that saved it. The first time
    it is linked, which also refuses a second attempt beside one that is on."""
    rows = BackupCopy.objects.select_for_update(of=("self",))
    copy = rows.filter(operation=operation).first()
    if copy is None:
        copy = _link(operation)
    # not in the storage: its old operation still says that it succeeded
    if copy is None or copy.state in (S.STORED, S.MISSING) or copy.error == NOT_IN_STORAGE:
        return
    if operation.state == OS.RUNNING and copy.state == S.UNHEARD:
        copy.state = S.SENDING  # else it waits until its job is started (`start_given`)
        copy.save(update_fields=["state"])
    elif operation.state == OS.NEEDS_ATTENTION:
        copy.state = S.UNHEARD
        copy.save(update_fields=["state"])
    elif operation.state == OS.SUCCEEDED:
        _stored(copy, operation)
    elif operation.state in services.TERMINAL:
        _ended(copy, *_why(operation))


def _link(operation: Operation) -> BackupCopy | None:
    if operation.state in services.TERMINAL:
        return None
    revision = operation.plan_revisions.order_by("-number").first()
    if revision is None:
        return None
    asked = revision.content["arguments"]
    copy, _ = BackupCopy.objects.select_for_update(of=("self",)).get_or_create(
        backup_id=asked["backup"], destination_id=asked["destination"]
    )
    if copy.state == S.STORED:
        raise _refuse(texts.ALREADY)
    last = copy.operation
    if (last and last.state not in services.TERMINAL) or _under_way(copy):
        raise _refuse(texts.UNDER_WAY)
    copy.operation, copy.state, copy.error, copy.code = operation, S.WAITING, "", ""
    copy.retry_at = None
    if not _was_seen(copy):  # else the old snapshot's store stays until `_stored` has a new one
        copy.repository_id = services.latest_effects(operation)[0]["store"]
    copy.save(update_fields=["operation", "state", "error", "code", "retry_at", "repository"])
    return copy


def _stored(copy: BackupCopy, operation: Operation) -> None:
    """The job read it back: only now is it stored, and the store one that had a backup. SHISO has
    not looked at it yet."""
    now = timezone.now()
    copy.state, copy.checked_at = S.STORED, now
    copy.snapshot = (operation.result or {})["output"]["snapshot"]
    copy.repository_id = services.latest_effects(operation)[0]["store"]
    copy.seen_at = copy.unseen_since = copy.look_tried_at = None
    copy.unseen_why = ""
    copy.save(
        update_fields=[
            "state", "checked_at", "snapshot", "repository", "seen_at", "unseen_since",
            "unseen_why", "look_tried_at",
        ]
    )  # fmt: skip
    Repository.objects.filter(pk=copy.repository_id, stored_at=None).update(stored_at=now)
    # A send that waited can end after a later run replaced the backup: the row stays, for it is
    # the only record of the snapshot.
    kept_again(copy)


def kept_again(copy: BackupCopy) -> None:
    """The copy is stored: its backup is one that is kept."""
    gone = (Backup.State.EXPIRED, Backup.State.LOST)
    Backup.objects.filter(pk=copy.backup_id, state__in=gone).update(
        state=Backup.State.UNSURE, expires_at=None
    )
    use_if_counting(copy)


def use_if_counting(copy: BackupCopy) -> None:
    if copy.counts:
        Backup.objects.filter(pk=copy.backup_id).update(state=Backup.State.USABLE, expires_at=None)


def not_in_storage(copy: BackupCopy) -> None:
    """SHISO opened the store and the backup is not in it as it was made."""
    from backup import services as backups  # it imports this module

    # before anything lets go of it: the snapshot's number stays in the history
    backups.say(copy.backup, "backup.copy_missing", copy.destination, snapshot=copy.snapshot)
    _ended(copy, NOT_IN_STORAGE, "")
    if copy.backup.state == Backup.State.USABLE:
        backups.left_without(copy)


def _why(operation: Operation) -> tuple[str, str]:
    """(word, code) of an attempt that is over without a stored copy."""
    task = AgentTask.objects.filter(operation=operation, step_id="step-1").first()
    if task is None or task.last_offered_at is None:
        return ("cancelled" if operation.state == OS.CANCELED else "not_started"), ""
    result = task.results.filter(state__in=job_watch.ENDED).first()
    start = answers.said(result.output) if result else {}
    if "invocation_id" in start and (heard := job_watch.end_of(operation, "step-1")):
        said = heard.verdict.output or {}
        return said.get("error", "failed"), said.get("code", "")
    if result and result.error_code.startswith("unsupported"):
        return "agent_too_old", ""
    word = start.get("error")
    if isinstance(word, str) and word in ERRORS:
        return word, ""
    return ("cancelled" if operation.state == OS.CANCELED else "not_started"), ""
