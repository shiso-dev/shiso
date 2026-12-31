"""What `server_config` offers: the server's answer about a deploy (`checks`, `effects`), and
signing an order for one environment, or for a service of a whole server (docs/
protocol/statement-v1.md). The Go agent package `internal/statement` checks it on the server; both
read the vectors in docs/protocol/vectors."""

import base64
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, NamedTuple

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.db import transaction

from base.audit import services as audit
from base.tenancy.models import Environment
from base.vault import services as vault
from fleet.agents import protocol
from fleet.agents.models import Host
from server_config.checks import ONE_ENVIRONMENT as ONE_ENVIRONMENT
from server_config.checks import TASK as TASK
from server_config.checks import check_step as check_step
from server_config.checks import keep_check_result as keep_check_result
from server_config.checks import no_answer as no_answer
from server_config.checks import odoo_of as odoo_of
from server_config.checks import read as read
from server_config.checks import readiness as readiness
from server_config.checks import request_check as request_check
from server_config.effects import plan_effects as plan_effects
from server_config.models import LastNumber

KEY_NAME = f"{vault.RESERVED}server_config.signing_key"
PREFIX = b"shiso-statement-v1\n"
MAX_BYTES = 64 * 1024
LIFETIME = timedelta(minutes=60)
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
SET_BY_SIGN = ("version", "number", "expires_at")


class StatementRefused(ValueError):
    """Not one complete, valid order. The text names the place, never the value."""


class Signed(NamedTuple):
    text: str  # exactly the bytes that are signed; the server refuses any other form of them
    signature: str


def _private_key() -> Ed25519PrivateKey:
    return Ed25519PrivateKey.from_private_bytes(base64.b64decode(vault.get(KEY_NAME)))


def public_key() -> str:
    """What the server's admin puts on the server (Base64 of the 32 bytes)."""
    return base64.b64encode(_private_key().public_key().public_bytes_raw()).decode()


def replace_key() -> str:
    """Put a new key in the place of the old one, which is not read: it may be lost. Returns the
    public half. Every server refuses the new key until its admin has put it there."""
    seed = Ed25519PrivateKey.generate().private_bytes_raw()
    with transaction.atomic():
        secret = vault.store(
            None, KEY_NAME, base64.b64encode(seed).decode(), "Signs orders for servers"
        )
        public = public_key()
        audit.record(
            None, "server_config.signing_key_replaced", secret, detail={"public_key": public}
        )
    return public


def _ascending(names: list[str]) -> bool:
    return all(a < b for a, b in zip(names, names[1:], strict=False))


def statement_problem(statement: Any) -> str | None:
    """Why this is not one valid order, or None. The schema, and what a schema cannot say: no
    character that JSON escapes (a line break would pass the schema's patterns), one spelling of
    each list, a size the server reads."""
    try:
        text = protocol.canonical_json(statement)
    except (TypeError, ValueError):
        return "not canonical JSON"
    if len(text) > MAX_BYTES:
        return f"larger than {MAX_BYTES} bytes"
    if b"\\" in text:
        return "a control character, a quote or a backslash"
    if problem := protocol.schema_problem("statement.json", statement):
        return problem
    try:
        datetime.strptime(statement["expires_at"], TIME_FORMAT)
    except ValueError:
        return "expires_at is no date"
    return _KIND_PROBLEMS[statement["kind"]](statement)


def _deploy_problem(statement: Mapping[str, Any]) -> str | None:
    deploy = statement["deploy"]
    files = [package["file"] for package in deploy["packages"]]
    backed_up = [backup["database"] for backup in deploy["backups"]]
    if backed_up and backed_up != deploy["databases"]:
        return "deploy.backups is not one of each database, in the order of databases"
    return _order_problem("deploy", {**deploy, "packages": files, "backups": backed_up})


def _setup_problem(statement: Mapping[str, Any]) -> str | None:
    setup = statement["setup"]
    if statement["service"] != f"systemd:{setup['unit']}":
        return "setup.unit is not the service of the order"
    part = setup.get(setup["part"], {})
    if setup["unit"] in part.get("also", ()):
        return "setup.deploy.also names the service itself"
    return _order_problem(f"setup.{setup['part']}", part)


def _order_problem(place: str, values: Mapping[str, Any]) -> str | None:
    """Lists whose order says nothing have one spelling. That of the add-ons folders does say
    something; it lies deeper than the values looked at here."""
    for name, names in values.items():
        if isinstance(names, list) and not _ascending(names):
            return f"{place}.{name} is not in ascending order without a repeat"
    return None


_KIND_PROBLEMS = {"deploy": _deploy_problem, "setup": _setup_problem}


def sign(statement: Mapping[str, Any], server: Host | None = None) -> Signed:
    """Sign one order. The caller has judged the approval just now and gives every field but
    `SET_BY_SIGN`; each order gets a number higher than the last of its environment. An order for a
    service of the whole server names no environment: the caller gives the server itself."""
    set_here = (*SET_BY_SIGN, "environment") if server else SET_BY_SIGN
    if given := [name for name in set_here if name in statement]:
        raise StatementRefused(f"Set by signing, not by the caller: {', '.join(given)}")
    if server and server.machine_id != statement.get("machine_id"):
        raise StatementRefused("Not signed: the order is for another server")
    if not server and statement.get("environment") == 0:
        raise StatementRefused("Not signed: an order for a server needs the server")
    now = protocol.server_time_ms()
    ends = datetime.fromtimestamp(now // 1000, UTC) + LIFETIME
    whole = {
        **statement,
        **({"environment": 0} if server else {}),
        "version": 1,
        "number": now,
        "expires_at": ends.strftime(TIME_FORMAT),
    }
    if problem := statement_problem(whole):
        raise StatementRefused(f"Not signed: {problem}")
    key = _private_key()
    with transaction.atomic():
        whole["number"] = _next_number(whole["environment"], server, now)
        text = protocol.canonical_json(whole)
    return Signed(text.decode(), base64.b64encode(key.sign(PREFIX + text)).decode())


def _next_number(environment: int, server: Host | None, now: int) -> int:
    """The time in milliseconds, so that it is higher than every earlier one also after SHISO was
    restored from its own backup; one more than the last when the clock stands still or went back.
    The row of the environment, or of the server, is locked, so two orders never share a number."""
    owner: dict[str, Any]
    if server:
        owner = {"server": Host.objects.select_for_update(no_key=True).get(pk=server.pk)}
    else:
        rows = Environment.objects.select_for_update(no_key=True)
        owner = {"environment": rows.get(pk=environment)}
    last = LastNumber.objects.filter(**owner).first()
    number = max(now, last.number + 1) if last else now
    LastNumber.objects.update_or_create(**owner, defaults={"number": number})
    return number
