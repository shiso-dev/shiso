"""How a log read reaches the agent and comes back. No line is written
anywhere: the request waits in a row of parameters, the reply travels on the PostgreSQL bus.

    browser worker --row of parameters + wake-up--> agent's long poll (the async process)
    agent --POST reply--> any worker --publish chunks--> bus --> browser worker (listening)

The row is what makes a request survive the moment the agent is between two polls; the bus only
wakes a poll that is waiting. The row also says who is waiting: it stays, claimed and without its
parameters, until the reply, the person leaving or `expires_at`.
"""

import json
import uuid
from datetime import timedelta
from typing import Any, Protocol
from uuid import UUID

from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

from base import bus
from base.accounts.models import User
from monitoring.logs.chunks import Assembler, Incomplete, split
from monitoring.models import LogRequest

REPLY_TIMEOUT = 15.0  # seconds the browser's worker waits for a whole reply
POLL_TIMEOUT = 20.0  # seconds one agent long poll waits for a request
REQUEST_TTL = 20  # seconds a read may hold its place, over REPLY_TIMEOUT: a dead process leaves one
REQUEST_ID_LENGTH = 16  # hex characters; the channel name must stay under 63 bytes
WAKE_CHANNEL = bus.register("logs.req")  # the payload is the agent's key: "look in your requests"
MAX_WAITING_PER_PERSON = 3  # reads of one person, and of their service accounts, waiting at once
MAX_WAITING_PER_SERVER = 3  # of one server: a slow agent does not take every place
MAX_WAITING_PER_PERSON_AND_SERVER = 2  # so one place of a server is always for somebody else
# Reads waiting at once in all: each holds a thread of a web process, and one process alone has
# `--threads` of them (deploy/prod/compose.yaml), so the rest stay free for every other request.
MAX_WAITING = 6
REFUSED_REPLY = "reply_refused"  # the code of the error the platform itself puts on the bus


class LogsUnavailable(Exception):
    """The read did not complete; `reason` is a fixed word, `message` is for the person."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason, self.message = reason, message


class LogTransport(Protocol):
    def read(
        self, agent_id: UUID | str, request: dict[str, Any], by: int | None = None
    ) -> dict[str, Any]:
        """The agent's answer to one bounded request: {"reply": {...}} or {"error": {...}}.
        `by` is the person asking (the wait is counted against them)."""


def _key(agent_id: UUID | str) -> str:
    return str(agent_id).replace("-", "")


def reply_channel(agent_id: UUID | str, request_id: str) -> str:
    # the agent id is part of the name, so one agent cannot answer another's request
    return f"logs.rep.{_key(agent_id)}.{request_id}"


def publish_reply(agent_id: UUID | str, request_id: str, body: bytes) -> None:
    bus.publish_all(reply_channel(agent_id, request_id), split(body))


def refuse_reply(agent_id: UUID | str, request_id: str, message: str) -> None:
    """Tell the person at once that the agent's reply was not accepted, instead of a timeout."""
    error = {"error": {"code": REFUSED_REPLY, "message": message}}
    publish_reply(agent_id, request_id, json.dumps(error).encode())


def prune() -> None:
    """Rows past `expires_at` go (a worker that died leaves one); nothing waits for them."""
    LogRequest.objects.filter(expires_at__lte=timezone.now()).delete()


def claim(agent_id: UUID | str) -> dict[str, Any] | None:
    """The oldest live request for this agent, marked taken so no second poll gets it. Its
    parameters go from the row at once: the agent has them, and they may hold a search text."""
    with transaction.atomic():
        row = (
            LogRequest.objects.select_for_update(skip_locked=True)
            .filter(agent_id=agent_id, claimed_at__isnull=True, expires_at__gt=timezone.now())
            .order_by("id")
            .first()
        )
        if row is None:
            return None
        params, row.params, row.claimed_at = row.params, {}, timezone.now()
        row.save(update_fields=["params", "claimed_at"])
    return {"id": row.request_id, "query": params}


def take(agent_id: UUID | str, request_id: str) -> bool:
    """True once for a request this agent claimed: the reply is accepted for it and no other."""
    gone, _ = LogRequest.objects.filter(
        request_id=request_id, agent_id=agent_id, claimed_at__isnull=False
    ).delete()
    return gone == 1


def _reads_of(by: int) -> Q:
    """The reads of a person and of the service accounts they own, whichever of them asks."""
    owner = User.objects.filter(pk=by).values_list("service_account_owner_id", flat=True).first()
    person = owner or by
    return Q(requested_by_id=person) | Q(requested_by__service_account_owner_id=person)


def _admit(agent_id: UUID | str, rid: str, request: dict[str, Any], by: int | None) -> None:
    """Create the row, unless too many reads already wait. One at a time, so two reads cannot both
    take the last place."""
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(hashtext('monitoring.logs.waiting'))")
        waiting = LogRequest.objects.filter(expires_at__gt=timezone.now())
        here = waiting.filter(agent_id=agent_id)
        person = None if by is None else _reads_of(by)
        if (
            waiting.count() >= MAX_WAITING
            or here.count() >= MAX_WAITING_PER_SERVER
            or person is not None
            and (
                waiting.filter(person).count() >= MAX_WAITING_PER_PERSON
                or here.filter(person).count() >= MAX_WAITING_PER_PERSON_AND_SERVER
            )
        ):
            raise LogsUnavailable("busy", "Too many log reads are waiting: try again in a moment.")
        LogRequest.objects.create(
            request_id=rid,
            agent_id=agent_id,
            requested_by_id=by,
            params=request,
            expires_at=timezone.now() + timedelta(seconds=REQUEST_TTL),
        )


class BusTransport:
    def __init__(self, timeout: float = REPLY_TIMEOUT) -> None:
        self.timeout = timeout

    def read(
        self, agent_id: UUID | str, request: dict[str, Any], by: int | None = None
    ) -> dict[str, Any]:
        rid = uuid.uuid4().hex[:REQUEST_ID_LENGTH]
        assembler = Assembler()
        prune()
        with bus.subscribe([reply_channel(agent_id, rid)]) as sub:  # listen before asking
            _admit(agent_id, rid, request, by)
            try:
                bus.publish(WAKE_CHANNEL, _key(agent_id))
                for _c, message in sub.messages(self.timeout):
                    assembler.add(message)
                    if assembler.complete:
                        return self._answer(json.loads(assembler.join()))
            except Incomplete as exc:
                raise LogsUnavailable(
                    exc.reason, "The reply was damaged on the way: try again."
                ) from None
            finally:
                LogRequest.objects.filter(request_id=rid).delete()  # taken, or the person left
        if assembler.parts:
            raise LogsUnavailable("missing_chunk", "Part of the reply did not arrive: try again.")
        raise LogsUnavailable("no_reply", "The server's agent did not answer in time.")

    @staticmethod
    def _answer(document: dict[str, Any]) -> dict[str, Any]:
        if document.get("error", {}).get("code") == REFUSED_REPLY:
            raise LogsUnavailable(
                REFUSED_REPLY, "The server's agent sent a reply the platform refused: try again."
            )
        return document


_transport: LogTransport = BusTransport()


def get() -> LogTransport:
    return _transport


def use(transport: LogTransport) -> LogTransport:
    """Swap the transport (a test's fake); returns the one it replaced."""
    global _transport
    old, _transport = _transport, transport
    return old
