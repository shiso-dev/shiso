"""The signed webhook kind: Standard Webhooks v1 (https://www.standardwebhooks.com), audit F49.

Headers `webhook-id`, `webhook-timestamp`, `webhook-signature`. The signature is `v1,` plus the
base64 HMAC-SHA256 of `id.timestamp.body`, keyed by the base64 part of a `whsec_` secret; during a
change two secrets sign and the header holds one entry for each. The connection goes to an address
`target_check` already checked, with the original name for Host and the certificate; a redirect is
never followed and the response body is never read or kept. One attempt has one time limit and
sends nothing once it is given up (`base.deadline`). If the limit passes after the request was
sent, the receiver may have it: the `webhook-id` is the same on every retry of a delivery, so a
receiver that keeps the ids sees a retry as the same message."""

import base64
import hashlib
import hmac
import http
import json
import socket
import ssl
import uuid
from datetime import datetime
from http.client import HTTPException, HTTPSConnection
from time import monotonic
from typing import TYPE_CHECKING, Any

from django.utils import timezone

from base.deadline import Tether, run_within
from monitoring.channels import contract
from monitoring.channels.contract import ChannelKind, Message, SendResult
from monitoring.channels.target_check import Target, TargetRefused, check_target

if TYPE_CHECKING:
    from monitoring.models import Channel

TOLERANCE_SECONDS = 300  # a receiver rejects a timestamp further than this from its clock
MAX_SECRETS = 2
STATES = {"opened": "triggered", "reminder": "triggered", "recovered": "resolved"}
PREFIX = "whsec_"


def _key(secret: str) -> bytes:
    return base64.b64decode(secret.removeprefix(PREFIX), validate=True)


def sign(secrets: list[str], msg_id: str, timestamp: int, body: str) -> str:
    if not 1 <= len(secrets) <= MAX_SECRETS:
        raise ValueError(f"sign with one or two secrets, not {len(secrets)}")
    text = f"{msg_id}.{timestamp}.{body}".encode()
    return " ".join(
        "v1," + base64.b64encode(hmac.new(_key(s), text, hashlib.sha256).digest()).decode()
        for s in secrets
    )


def verify(
    secrets: list[str], headers: dict[str, str], body: str, now: datetime | None = None
) -> bool:
    """What a receiver does: reject an old or future timestamp, then accept any matching entry."""
    try:
        timestamp = int(headers["webhook-timestamp"])
        given = headers["webhook-signature"].split(" ")
        msg_id = headers["webhook-id"]
    except (KeyError, ValueError):
        return False
    if abs((now or timezone.now()).timestamp() - timestamp) > TOLERANCE_SECONDS:
        return False
    expected = sign(secrets, msg_id, timestamp, body).split(" ")
    return any(hmac.compare_digest(e, g) for e in expected for g in given)


class PinnedConnection(HTTPSConnection):
    """Connects to one already-checked address and validates the certificate for the name."""

    def __init__(self, target: Target, address: str, timeout: float) -> None:
        super().__init__(
            target.host, target.port, timeout=timeout, context=ssl.create_default_context()
        )
        self.address = address
        self.tether = Tether()  # the attempt's own, set by the caller before `request`

    def connect(self) -> None:
        raw = self.tether.hold(socket.create_connection((self.address, self.port), self.timeout))
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)  # type: ignore[attr-defined]
        self.tether.check()  # given up during the handshake: not one byte of the request goes out

    def send(self, data: Any) -> None:
        self.tether.check()
        super().send(data)


def _status(code: int) -> str:
    try:
        return f"HTTP {code} {http.HTTPStatus(code).phrase}"
    except ValueError:
        return f"HTTP {code}"


def post(channel: "Channel", payload: dict[str, Any]) -> SendResult:
    """POST `payload` as signed JSON. Used by the kind and by the heartbeat."""
    timeout = min(channel.timeout or 10, contract.MAX_TIMEOUT)
    started = monotonic()
    try:  # the name lookup is a step like the others: it has the timeout and counts in the total
        target = run_within(
            timeout,
            Tether(),
            lambda: check_target(channel.url, allow_private=channel.allow_private),
        )
    except TargetRefused as exc:
        return SendResult(ok=False, error=str(exc))
    except TimeoutError:
        return SendResult(ok=False, error="Timed out.")
    looked_up = monotonic() - started
    secrets = [
        s for s in (channel.secret("signing_secret"), channel.secret("signing_secret_next")) if s
    ]
    if not secrets:
        return SendResult(ok=False, error="No signing secret is set.")
    delivery = contract.current_delivery_id.get()
    msg_id = f"msg_{delivery}" if delivery is not None else f"msg_{uuid.uuid4().hex}"
    body = json.dumps(payload, separators=(",", ":"))
    now = int(timezone.now().timestamp())
    try:
        headers = {
            "content-type": "application/json",
            "webhook-id": msg_id,
            "webhook-timestamp": str(now),
            "webhook-signature": sign(secrets, msg_id, now, body),
            **channel.extra_headers(),
        }
    except ValueError:
        return SendResult(ok=False, error="The signing secret is not a valid whsec_ secret.")
    # read again after the secrets: ones stored for a new address must not go to the old one
    if (
        not type(channel)
        .objects.filter(pk=channel.pk, url=channel.url, allow_private=channel.allow_private)
        .exists()
    ):
        return SendResult(ok=False, error=contract.ADDRESS_CHANGED)
    return _connect_and_post(target, headers, body, timeout, spent=looked_up)


def _connect_and_post(
    target: Target, headers: dict[str, str], body: str, timeout: int, spent: float = 0
) -> SendResult:
    """One budget for the whole attempt (`total_seconds`): every address, and a receiver that
    sends a byte at a time cannot hold it open for longer. `timeout` is for each step."""
    tether = Tether()
    total = contract.total_seconds(timeout) - spent
    try:
        return run_within(
            total, tether, lambda: _post_to_each(target, headers, body, timeout, total, tether)
        )
    except TimeoutError:
        return SendResult(ok=False, error="Timed out.")


def _post_to_each(
    target: Target, headers: dict[str, str], body: str, timeout: int, total: float, tether: Tether
) -> SendResult:
    """The next address is tried only when connecting failed: once a receiver may have the request,
    a second post would tell it twice."""
    error = "No address answered."
    deadline = monotonic() + total  # one budget for every address, not one for each
    for address in target.addresses:
        tether.check()
        left = deadline - monotonic()
        if left <= 0:
            return SendResult(ok=False, error="Timed out.")
        connection = PinnedConnection(target, address, min(left, timeout))
        connection.tether = tether
        try:
            connection.connect()
            return _request(connection, target.path, headers, body)
        except OSError as exc:
            error = _failure(exc)
        finally:
            connection.close()
    return SendResult(ok=False, error=error)


def _failure(exc: Exception) -> str:
    """The type only: what a receiver sent back, or an echo of our headers, is never kept."""
    if isinstance(exc, TimeoutError):
        return "Timed out."
    return f"{type(exc).__name__}: could not connect or send"


def _request(
    connection: PinnedConnection, path: str, headers: dict[str, str], body: str
) -> SendResult:
    try:
        connection.request("POST", path, body.encode(), headers)
        code = connection.getresponse().status  # the body is never read
    except ValueError:  # a header value http.client refuses; its message would repeat the value
        return SendResult(ok=False, error="An extra header has a value that cannot be sent.")
    except (OSError, HTTPException) as exc:
        return SendResult(ok=False, error=_failure(exc))
    return SendResult(ok=200 <= code < 300, error="" if 200 <= code < 300 else _status(code))


class WebhookKind(ChannelKind):
    key = "webhook"
    label = "Signed webhook"
    contract = 1
    fields = ("url", "allow_private", "timeout")
    secrets = ("signing_secret", "signing_secret_next")
    per_person = False  # a webhook is told through an extra recipient that names it

    def send(self, message: Message, channel: "Channel", recipient: Any) -> SendResult:
        return post(
            channel,
            {
                "incident_id": message.incident_id,
                "state": STATES[message.kind],
                "severity": message.severity,
                "kind": message.kind,
                "event_type": message.event_type,
                "environment": message.environment,
                "project": message.project,
                "server": message.server,
                "link": message.link,
            },
        )
