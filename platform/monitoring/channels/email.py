"""The email kind: the message text. It is sent through the first active outgoing mail server
(`base.mail_server`); the channel itself has no settings."""

from typing import TYPE_CHECKING, Any

from base.mail_server import services
from monitoring.channels.contract import ChannelKind, Message, SendResult

if TYPE_CHECKING:
    from monitoring.models import Channel


def _words(key: str) -> str:
    return key.replace("_", " ")


def subject_of(message: Message) -> str:
    verb = "recovered" if message.kind == "recovered" else message.severity
    where = " ".join(  # a name may hold a line break
        (message.environment or message.server or "the platform").split()
    )
    return f"SHISO {verb}: {_words(message.event_type)} on {where}"


def body_of(message: Message) -> str:
    return (
        f"{_words(message.event_type).capitalize()} ({message.severity}), {message.kind}.\n"
        f"Environment: {message.environment or '-'}\n"
        f"Project: {message.project or '-'}\n"
        f"Server: {message.server or '-'}\n\n"
        f"{message.link}\n"
    )


def address_of(recipient: Any) -> str:
    """An extra recipient has an `address`; a person has an `email`."""
    return str(getattr(recipient, "address", "") or getattr(recipient, "email", ""))


class EmailKind(ChannelKind):
    key = "email"
    label = "Email"
    contract = 1
    takes_address = True

    def send(self, message: Message, channel: "Channel", recipient: Any) -> SendResult:
        if services.first_active() is None:
            return SendResult(ok=False, error=services.NO_SERVER, skipped=True)
        address = address_of(recipient)
        if not address:
            reason = "This person has no email address."
            return SendResult(ok=False, error=reason, skipped=True)
        sent = services.send(address, subject_of(message), body_of(message))
        return SendResult(ok=sent.ok, error=sent.error)
