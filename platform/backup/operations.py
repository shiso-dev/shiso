""" "Test from the server" of a backup destination as an operation: the transfer job of one
environment writes, reads back, compares and removes a small file, on each server of the
environment's databases. SHISO only starts a job that the server's administrator allowed. What it
is told and what of its answers is kept is decided here."""

import json
import re
from typing import Any

from django.core.exceptions import ValidationError
from django.utils.crypto import salted_hmac

from backup import actions
from base.accounts.models import User
from base.accounts.permission_keys import MANAGE_CONNECTIONS
from base.backup_storage.connection import read_endpoint
from base.backup_storage.models import Destination
from base.backup_storage.services import destinations_for
from base.tenancy.models import Environment
from fleet.agents import tools
from fleet.agents.job_answers import CURSOR, RUN, fits
from fleet.operations import leases, services
from fleet.operations.actions import Action

TEST = "backup.destination.test"
START, ASK = "core.transfer.test", "core.transfer.status"
# The job ends itself after 2 minutes; then its unit has a minute to stop.
LONGEST_SECONDS = 180
GAP_SECONDS = 15
KINDS = ("s3", "local")

REFUSAL = "Your role does not allow testing a destination from a server."
# One text for another client's, an archived one and a missing one: nobody learns which it is.
MISSING = "This environment has no such destination."
NOT_FROM_A_SERVER = "This kind of destination cannot be tested from a server."
NO_SERVER = "This environment has no server with a database to test from."

# As the agent says them (agent/internal/jobs/transfer/output.go).
ERRORS = frozenset(
    {
        "bad_request", "other_environment", "no_secrets", "not_found", "address_refused",
        "private_address",
        "unreachable", "redirect", "answer_too_long", "storage", "other_content", "not_removed",
        "restic_missing", "restic_failed", "not_allowed_folder", "folder_unsafe", "cannot_write",
        "stopped", "failed", "time_limit", "memory_limit", "ended_without_result",
    }
)  # fmt: skip
CODE = re.compile(r"login_refused|no_bucket|full|clock|http_[1-5][0-9]{2}", re.ASCII)
UNTIL = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", re.ASCII)


def _validate(arguments: Any) -> dict[str, Any]:
    ok = isinstance(arguments, dict) and set(arguments) == {"destination"}
    if not ok or type(arguments["destination"]) is not int or not 0 < arguments["destination"]:
        raise ValidationError({"arguments": ['Expected {"destination": its number}.']})
    return dict(arguments)


def _refuse(text: str) -> ValidationError:
    return ValidationError({"targets": [text]})


def _destination(environment_id: int, pk: int) -> Destination | None:
    """The destination while this environment may use it."""
    environment = Environment.objects.get(pk=environment_id)
    return destinations_for(environment).filter(pk=pk).first()


def place_hash(destination: Destination) -> str:
    """Changes when where the storage is, or who asks, changes; says neither."""
    text = json.dumps(destination.place(), sort_keys=True)
    return salted_hmac("backup.destination.test", text, algorithm="sha256").hexdigest()


def _plan(
    targets: list[dict[str, Any]], arguments: dict[str, Any], viewer: User
) -> list[dict[str, Any]]:
    """The steps are read by all who see the operation, so they name the destination by its number
    and hold nothing of where an S3 storage is: its job is told that with the login."""
    if len(targets) != 1:
        raise _refuse("Give exactly one environment.")
    environment_id = targets[0]["id"]
    destination = _destination(environment_id, arguments["destination"])
    if destination is None:
        raise _refuse(MISSING)
    if destination.kind not in KINDS:
        raise _refuse(NOT_FROM_A_SERVER)
    if destination.kind == "s3" and (problem := tools.problem("restic")):
        raise _refuse(problem)
    servers = sorted({db.host_id for db in actions.databases(environment_id) if db.host_id})
    if not servers:
        raise _refuse(NO_SERVER)
    args = {"unit": f"shiso-job-transfer-e{environment_id}.service", "kind": destination.kind}
    if destination.kind == "local":
        args["folder"] = destination.folder
    return [
        {
            "effect": "agent_task",
            "step_id": f"step-{number}",
            "task_type": START,
            "args": args,
            "resource": f"{leases.TURN}{host_id}",
            "host_id": host_id,
            "destination": destination.pk,
            "place": place_hash(destination),
            "watch": {
                "task_type": ASK,
                "longest_seconds": LONGEST_SECONDS,
                "gap_seconds": GAP_SECONDS,
            },
        }
        for number, host_id in enumerate(servers, start=1)
    ]


def _secrets(operation: Any, task: Any) -> dict[str, str]:
    """The login of this operation's destination and where it is, while the person still holds the
    permission, the environment may still use it, and it is what the plan saw. {} else."""
    content = operation.plan_revisions.order_by("-number")[0].content
    step = next((e for e in content["effects"] if e["step_id"] == task.step_id), None)
    if step is None or task.type != START or step["args"]["kind"] != "s3":
        return {}
    destination = _destination(operation.targets[0]["id"], step["destination"])
    if (
        destination is None
        or place_hash(destination) != step["place"]
        or not services.holds_capability(
            operation.principal, MANAGE_CONNECTIONS, TEST, operation.targets
        )
        or not (secret := destination.read_secret())
    ):
        return {}
    return storage_values(destination, secret)


def storage_values(destination: Destination, secret: str) -> dict[str, str]:
    """What the transfer job is told of an S3 storage: the login and where it is."""
    where = {
        name: getattr(destination, name) for name in ("region", "bucket", "folder", "allow_private")
    }
    # As SHISO reads it (a name in small letters), so the server takes what SHISO takes.
    where["endpoint"] = f"https://{read_endpoint(destination.endpoint)}"
    return {
        "STORAGE_KEY_ID": destination.access_key_id,
        "STORAGE_SECRET": secret,
        "STORAGE_PLACE": json.dumps(where),
    }


def _answer(output: dict[str, Any]) -> dict[str, Any]:
    kept = kept_answer(output, ERRORS)
    if kept["state"] == "done" and fits(UNTIL, output.get("until")):
        kept["until"] = output["until"]
    return kept


def kept_answer(output: dict[str, Any], errors: frozenset[str]) -> dict[str, Any]:
    """What is stored of an answer about the job: fixed words only, because a server can be taken
    over and a storage can put anything, the login too, into what it says."""
    state = output.get("state")
    ids = fits(RUN, output.get("invocation_id")) and fits(CURSOR, output.get("cursor"))
    if not ids or state not in ("running", "done", "failed"):
        raise ValidationError("The answer of the server's transfer job cannot be read.")
    kept = {key: output[key] for key in ("state", "invocation_id", "cursor")}
    if state == "failed":
        error = output.get("error")
        kept["error"] = error if isinstance(error, str) and error in errors else "failed"
        if fits(CODE, output.get("code")):
            kept["code"] = output["code"]
    return kept


def _rows(effects: list[dict[str, Any]], viewer: User) -> list[dict[str, Any]]:
    return [
        {
            "what": "Test the destination from the server",
            "file": "",
            "before": "",
            "after": "A small file is written, read back and removed",
        }
        for _ in effects
    ]


ACTION = Action(
    title="Destination test",
    version=1,
    validate=_validate,
    plan=_plan,
    requires_approval=False,  # it changes nothing but a file of its own
    target_types=frozenset({"environment"}),
    capability=MANAGE_CONNECTIONS,
    refusal=REFUSAL,
    runs_plan=True,
    check_answer=_answer,
    secrets=_secrets,
    rows=_rows,
)
