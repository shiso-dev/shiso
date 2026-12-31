"""The email kind: the message text. It goes through the queue of `base.mail_server`, which sends
through the first active outgoing mail server; the channel itself has no settings.

A delivery is handed over at its first attempt. The queue asks `compose` for the email at each
attempt, so the recipient is checked again every time, and tells `settled` the result, which the
delivery log shows."""

from typing import TYPE_CHECKING, Any

from django.db import transaction

from base.mail_server import queue, services
from monitoring import recipients
from monitoring.channels import contract
from monitoring.channels.contract import ChannelKind, Message, SendResult
from monitoring.delivery import message_for
from monitoring.models import Delivery

if TYPE_CHECKING:
    from base.mail_server.models import OutgoingMail
    from monitoring.models import Channel

SOURCE = "monitoring.delivery"
NO_ADDRESS = "This person has no email address."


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


def content_of(message: Message, to: str = "") -> queue.Content:
    return queue.Content(subject=subject_of(message), text=body_of(message), to=to)


def compose(mail: "OutgoingMail") -> queue.Content | queue.Skip:
    row = (
        Delivery.objects.select_related("channel", "incident__rule", "incident__host")
        .select_related("incident__environment__project", "recipient_user", "recipient")
        .filter(mail=mail)
        .first()
    )
    if row is None:
        return queue.Skip("The alert delivery was removed.")
    if not row.channel.active:
        return queue.Skip("The channel is switched off.")
    if reason := recipients.skip_reason(row):
        return queue.Skip(reason)
    # Without a mail server an alert email is no failure; one that was tried waits for the server.
    if mail.attempts <= 1 and services.first_active() is None:
        return queue.Skip(services.NO_SERVER)
    if not (address := address_of(row.recipient_user or row.recipient)):
        return queue.Skip(NO_ADDRESS)
    return content_of(message_for(row), to=address)


def settled(mail: "OutgoingMail") -> None:
    """The delivery log shows what the queue knows."""
    Delivery.objects.filter(mail=mail).update(
        state=mail.state,
        attempts=mail.attempts,
        next_attempt_at=mail.next_attempt_at,
        last_error=mail.last_error,
        sent_at=mail.stopped_at if mail.state == mail.State.SENT else None,
    )


def hand_over(delivery_id: int, address: str) -> "OutgoingMail":
    """The queue row and the link to it, together, the claimed attempt counted on both."""
    with transaction.atomic():
        # only once: a delivery already handed over keeps its one row
        row = Delivery.objects.select_for_update().get(pk=delivery_id, mail__isnull=True)
        row.mail = queue.add(
            address,
            source=SOURCE,
            source_id=row.pk,
            priority=queue.ALERT,
            attempts=row.attempts,
        )
        row.save(update_fields=["mail"])
    return row.mail


class EmailKind(ChannelKind):
    key = "email"
    label = "Email"
    contract = 1
    takes_address = True

    def send(self, message: Message, channel: "Channel", recipient: Any) -> SendResult:
        delivery_id = contract.current_delivery_id.get()
        # for a delivery `compose` decides: one that was tried waits for the server
        if delivery_id is None and services.first_active() is None:
            return SendResult(ok=False, error=services.NO_SERVER, skipped=True)
        address = address_of(recipient)
        if not address:
            return SendResult(ok=False, error=NO_ADDRESS, skipped=True)
        if delivery_id is None:  # tried once
            row = queue.add(address, priority=queue.ALERT, attempts=1)
            row = queue.attempt(row, content_of(message))
        else:
            row = queue.attempt(hand_over(delivery_id, address))
        return SendResult(
            ok=row.state == row.State.SENT,
            error=row.last_error,
            skipped=row.state == row.State.SKIPPED,
        )
