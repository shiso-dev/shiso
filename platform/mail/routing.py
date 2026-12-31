"""Who is told about a message, and how. The rows are written in the posting transaction, and an
email is queued in it: a post that is rolled back sends none. Without an active mail server every
row goes to the bell (`compose.settled` does the same for an email that is given up). One author
causes at most `mail.email_hourly_limit` of these emails in an hour; the rest go to the bell."""

from collections.abc import Iterable
from datetime import timedelta
from typing import Any

from django.db import connection, transaction
from django.utils import timezone

from base.accounts.services import is_system_actor
from base.audit import services as audit
from base.audit.models import AuditEvent
from base.configuration.values import settings_value
from base.mail_server import queue
from base.mail_server.models import OutgoingMail
from base.mail_server.services import first_active
from mail import access, followers, live
from mail.models import Channel, Message, Notification, PersonSettings
from mail.outgoing import compose

LIMIT_LOCK = 1  # the first key of the two-key advisory lock of one author's count
LIMIT_REACHED = "mail.email_limit_reached"
HOUR = timedelta(hours=1)
CLOCKS_APART = timedelta(minutes=5)  # how far ahead another process's clock may be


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
    _hold_back(message, [row for row in rows if row.channel == Channel.EMAIL])
    _queue_emails(Notification.objects.bulk_create(rows), message.author_id)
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


def _hold_back(message: Message, emails: list[Notification]) -> None:
    """Turn the emails above the author's hourly limit into unread bell rows, in order of person.
    The queue's rows are the count, and the lock keeps a second process out until this commits."""
    if not emails or message.author is None or is_system_actor(message.author):
        return
    author = message.author
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", [LIMIT_LOCK, author.pk])
    now = timezone.now()  # after the lock: what was waited for is in the hour
    hour = (now - HOUR, now + CLOCKS_APART)
    used = OutgoingMail.objects.filter(caused_by=author.pk, created_at__range=hour).count()
    limit = int(settings_value("mail.email_hourly_limit"))
    held = sorted(emails, key=lambda row: row.person_id)[max(limit - used, 0) :]
    if not held:
        return
    for row in held:
        row.channel, row.read_at = Channel.BELL, None
    recorded = AuditEvent.objects.filter(
        action=LIMIT_REACHED,
        target_type=author._meta.label_lower,
        target_id=str(author.pk),
        occurred_at__range=hour,
    )
    if not recorded.exists():
        audit.record(author, LIMIT_REACHED, author, detail={"limit": limit})


def _queue_emails(rows: list[Notification], author: int | None) -> None:
    emails = [row for row in rows if row.channel == Channel.EMAIL]
    for row in emails:
        row.mail = queue.add(
            row.person.email, source=compose.SOURCE, source_id=row.pk, caused_by=author
        )
    Notification.objects.bulk_update(emails, ["mail"])


def withdraw(messages: Iterable[int]) -> None:
    """These messages are about to be deleted, their notifications with them, and every email of
    theirs that no worker has taken yet. A taken one may be on its way, so it stays and counts
    against its author's limit; its next attempt finds no message and stops."""
    told = Notification.objects.filter(message__in=messages)
    unread = told.filter(read_at=None)
    live.wake(unread.values_list("person_id", flat=True).distinct())
    # locked first, so that a worker cannot take one between the look and the delete
    untried = OutgoingMail.objects.select_for_update().filter(
        pk__in=told.exclude(mail=None).values("mail_id"),
        state__in=OutgoingMail.WAITING,
        attempts=0,
    )
    OutgoingMail.objects.filter(pk__in=list(untried.values_list("pk", flat=True))).delete()
