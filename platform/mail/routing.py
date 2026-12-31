"""Who is told about a message, and how. The rows are written in the posting transaction, and an
email is queued in it: a post that is rolled back sends none. Without an active mail server every
row goes to the bell (`compose.settled` does the same for an email that is given up)."""

from collections.abc import Iterable
from typing import Any

from django.db import transaction
from django.utils import timezone

from base.mail_server import queue
from base.mail_server.models import OutgoingMail
from base.mail_server.services import first_active
from mail import access, followers, live
from mail.models import Channel, Message, Notification, PersonSettings
from mail.outgoing import compose


@transaction.atomic
def notify(message: Message, mentions: Iterable[int] = ()) -> None:
    """One row per person: the followers of the message's subtype (a note has none) and the people
    mentioned, without the author and without anyone who cannot read the record now."""
    told = set(mentions)
    if message.subtype is not None:
        told |= followers.subscribed(message.model, message.record_id, message.subtype)
    told.discard(message.author_id or 0)
    api = access.chatter_api(message.model) if told else None
    if api is None:
        return
    people = access.readers(api, message.record_id, told)
    chosen = dict(
        PersonSettings.objects.filter(person__in=people).values_list("person_id", "notification")
    )
    now = timezone.now()
    can_send = first_active() is not None
    rows = []
    for person in people:
        # an address that was removed leaves nowhere to send to
        channel = chosen.get(person.pk, Channel.BELL) if can_send and person.email else Channel.BELL
        # an email counts as read once it is queued, as in Odoo
        read_at = now if channel == Channel.EMAIL else None
        rows.append(Notification(message=message, person=person, channel=channel, read_at=read_at))
    _queue_emails(Notification.objects.bulk_create(rows))
    live.wake(row.person_id for row in rows if row.channel == Channel.BELL)


def tell_new_address(messages: Iterable[int], actor: Any) -> None:
    """A person whose email address somebody else changed is told in SHISO, whatever they chose:
    the new address may be the wrong one. The bell shows a fixed sentence (`inbox_api`)."""
    changed = Message.objects.filter(
        pk__in=messages, model=access.ACCOUNT, trackingvalue__field="email"
    ).exclude(record_id=str(getattr(actor, "pk", "")))
    for message in changed:
        if person := access.people().filter(pk=message.record_id).first():
            Notification.objects.create(message=message, person=person, channel=Channel.BELL)
            live.wake([person.pk])


def _queue_emails(rows: list[Notification]) -> None:
    emails = [row for row in rows if row.channel == Channel.EMAIL]
    for row in emails:
        row.mail = queue.add(row.person.email, source=compose.SOURCE, source_id=row.pk)
    Notification.objects.bulk_update(emails, ["mail"])


def withdraw(messages: Iterable[int]) -> None:
    """These messages are about to be deleted, their notifications with them, and every email of
    theirs that has not left yet."""
    told = Notification.objects.filter(message__in=messages)
    unread = told.filter(read_at=None)
    live.wake(unread.values_list("person_id", flat=True).distinct())
    OutgoingMail.objects.filter(
        pk__in=told.exclude(mail=None).values("mail_id"), state__in=OutgoingMail.WAITING
    ).delete()
