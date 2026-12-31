"""The channel contract (decisions 0157, 0158, 0170 point 5): a kind has a key, a `contract`
version checked at load like a module contract, the names of its settings, and `send`. A chat
add-on (Slack, Teams, Telegram) is a small module that registers one kind over the core webhook
code; see monitoring/README.md."""

from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar

from django.core.exceptions import ImproperlyConfigured

from base.mail_server.services import ADDRESS_CHANGED as ADDRESS_CHANGED
from base.mail_server.services import MAX_TIMEOUT as MAX_TIMEOUT  # seconds a channel may wait
from base.mail_server.services import total_seconds as total_seconds  # and for a whole send

if TYPE_CHECKING:
    from monitoring.models import Channel

CONTRACT = 1  # the newest kind contract this core understands

# The delivery being sent, set by `delivery.send_due` around `send`. A kind that wants a key the
# receiver can de-duplicate on (the webhook's `webhook-id`) reads it, so every retry of one
# delivery carries the same key and two deliveries never share one.
current_delivery_id: ContextVar[int | None] = ContextVar("current_delivery_id", default=None)


@dataclass(frozen=True)
class Message:
    """What is told, and nothing else: no log line and no secret can be put in it."""

    incident_id: str
    kind: str  # opened, reminder, recovered
    severity: str
    event_type: str
    environment: str
    project: str
    link: str
    server: str = ""  # a server's incident only; one line


@dataclass(frozen=True)
class SendResult:
    ok: bool
    error: str = ""  # short; the caller scrubs it before it is stored
    skipped: bool = False  # nothing to send with: not tried, not retried, not a failure


class ChannelKind:
    """Subclass, set `key`, `contract` and `fields`, implement `send`, then `register`."""

    key: ClassVar[str]
    label: ClassVar[str] = ""  # what a person reads for the kind; blank: the key in words
    contract: ClassVar[int] = 1
    fields: ClassVar[tuple[str, ...]] = ()  # the Channel columns this kind's form shows
    secrets: ClassVar[tuple[str, ...]] = ()  # the write-only vault values of this kind
    per_person: ClassVar[bool] = True  # told to each person who receives alerts
    takes_address: ClassVar[bool] = False  # may be told to an extra recipient's email address

    def send(self, message: Message, channel: "Channel", recipient: Any) -> SendResult:
        """`recipient` is a person, an extra recipient, or None. Return, never raise, on failure."""
        raise NotImplementedError


_kinds: dict[str, type[ChannelKind]] = {}


def register(kind: type[ChannelKind]) -> None:
    if not 1 <= kind.contract <= CONTRACT:
        raise ImproperlyConfigured(
            f"channel kind {kind.key!r} needs contract {kind.contract}; "
            f"this core supports {CONTRACT}"
        )
    _kinds[kind.key] = kind


def unregister(key: str) -> None:
    _kinds.pop(key, None)


def kinds() -> dict[str, type[ChannelKind]]:
    return dict(_kinds)
