"""Who is told about a message, and how. The rows are written in the posting transaction."""

from collections.abc import Iterable

from mail import access, followers, live
from mail.models import Channel, Message, Notification, PersonSettings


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
    Notification.objects.bulk_create(
        Notification(message=message, person=p, channel=chosen.get(p.pk, Channel.BELL))
        for p in people
    )
    live.wake(p.pk for p in people if chosen.get(p.pk, Channel.BELL) == Channel.BELL)


def withdraw(messages: Iterable[int]) -> None:
    """These messages are about to be deleted, and their notifications with them."""
    unread = Notification.objects.filter(message__in=messages, read_at=None)
    live.wake(unread.values_list("person_id", flat=True).distinct())
