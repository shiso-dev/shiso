"""The email of one notification, written at each attempt from the message as it is now, for the
person it goes to: the queue's source `mail.notification` (`base.mail_server.queue`).

It holds the author, the record's name as the person's inbox shows it (`audit.targets.describe`),
the message's text and a link; never a tracked value or anything else of a linked record. Files are
attached while the whole email stays under `mail.email_max_mb`, else linked. One that cannot reach
the person goes to their bell (`settled`)."""

from math import ceil
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

from django.apps import apps
from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.files.storage import default_storage
from django.template.loader import render_to_string
from django.urls import reverse

from base.accounts.models import User
from base.accounts.services import is_system_actor
from base.audit.targets import describe_to
from base.configuration.values import settings_value
from base.mail_server import queue
from base.mail_server.models import OutgoingMail
from base.view_engine.registry import declarations
from mail import access, attachments, live, mention
from mail.models import Attachment, Channel, Message, Notification

SOURCE = "mail.notification"
REMOVED = "The message was removed."
NO_CHATTER = "The record has no chatter any more."
SWITCHED_OFF = "This person is switched off."
NO_ADDRESS = "This person has no email address."
NO_ACCESS = "This person can no longer open the record."
UNDELIVERABLE = (NO_ADDRESS, queue.BAD_ADDRESS)  # skipped, yet the person should still be told
HEADLINES = {
    Message.Kind.MESSAGE: "{author} wrote on {record}",
    Message.Kind.NOTE: "{author} added a note on {record}",
    Message.Kind.TRACKING: "{author} changed {record}",
}
# What an email says besides the message; the two parts (text, HTML) take it from here.
SENTENCES = {
    "open_label": "Open in SHISO",
    "answer": "To answer, open the record in SHISO. Replies to this email are not read.",
    "why": "You chose to be told by email.",
    "change": "Change this in Preferences.",
}
SEE_CHANGE = "Open the record to see what changed."
TOO_LARGE = "Files (too large to attach, sign in to SHISO to download):"
NOT_ATTACHED = "Files (not attached, sign in to SHISO to download):"
PART = 1024  # bytes of the headers of one part, generously


def compose(mail: OutgoingMail) -> queue.Content | queue.Skip:
    found = (
        Notification.objects.select_related("message__author", "message__subtype", "person")
        .filter(mail=mail)
        .first()
    )
    if found is None:
        return queue.Skip(REMOVED)
    message, person = found.message, found.person
    api = access.chatter_api(message.model)
    if api is None:
        return queue.Skip(NO_CHATTER)
    if reason := _refusal(api, message, person):
        return queue.Skip(reason)
    return _content(mail, api, message, person)


def settled(mail: OutgoingMail) -> None:
    """An email that is given up, or has no address to go to, comes back to the bell as unread.
    Once, and with no second email: the row is no longer one of an email."""
    if mail.state != OutgoingMail.State.GAVE_UP and mail.last_error not in UNDELIVERABLE:
        return
    rows = Notification.objects.filter(mail=mail, channel=Channel.EMAIL)
    people = list(rows.values_list("person_id", flat=True))
    rows.update(channel=Channel.BELL, read_at=None)
    live.wake(people)


def _refusal(api: Any, message: Message, person: User) -> str:
    if not person.is_active or person.is_archived:
        return SWITCHED_OFF
    if not person.email:
        return NO_ADDRESS
    return "" if access.readers(api, message.record_id, [person.pk]) else NO_ACCESS


def _record_name(api: Any, message: Message, person: User) -> str:
    """The record's kind and its name as the inbox shows it, joined as the browser's `recordName`
    does ("Environment: Project / Production"); the kind alone if it shows no name."""
    label = declarations()[api.model].form.label
    target: Any = SimpleNamespace(target_type=message.model, target_id=message.record_id)
    found = describe_to([target], person).get((message.model, message.record_id), {})
    name, parent = found.get("name", ""), found.get("context", "")
    if parent and not name.startswith(f"{parent} / "):
        name = f"{parent} / {name}"
    return f"{label}: {name}" if name else label


def _text(message: Message) -> str:
    """What the person wrote; of a tracked change only what kind it is, never a value."""
    if message.kind == Message.Kind.TRACKING:
        return message.subtype.name if message.subtype else ""
    people = mention.people_in([message.body])
    return mention.named(message.body, {p.pk: access.person_name(p) for p in people})


def _fits(files: list[Attachment], text: str) -> bool:
    """Whether the whole email stays under the limit once encoded: base 64 with its line breaks
    for a file, and the text in both parts, at most three bytes for one."""
    encoded = sum(ceil(f.size / 3) * 4 * 78 / 76 + PART for f in files)
    written = 2 * 3 * len(text.encode()) + 4 * PART
    return encoded + written <= int(settings_value("mail.email_max_mb")) * 1024 * 1024


def _read(files: list[Attachment]) -> list[queue.File]:
    found = []
    for file in files:
        with default_storage.open(attachments.path(file.checksum)) as stored:
            kind = file.image_type or "application/octet-stream"
            found.append(queue.File(file.name, stored.read(), kind))
    return found


def _files(message: Message, text: str) -> tuple[list[queue.File], list[dict[str, Any]], str]:
    """The files as they are attached, or else a link to each and why they are links."""
    files = list(message.attachments.order_by("pk"))
    why = TOO_LARGE
    if _fits(files, text):
        try:
            return _read(files), [], ""
        except OSError:  # this process does not see the filestore: a link still works
            why = NOT_ATTACHED
    links = [
        {
            "name": file.name,
            "size": file.size,
            "url": settings.SHISO_BASE_URL
            + reverse("api-mail-attachment-download", args=[file.pk]),
        }
        for file in files
    ]
    return [], links, why


def _thread_id(message: Message) -> str:
    """One fixed id for a record, so that mail programs keep its emails together."""
    content_type = ContentType.objects.get_for_model(apps.get_model(message.model)).pk
    host = urlsplit(settings.SHISO_BASE_URL).hostname
    return f"<record.{content_type}.{message.record_id}@{host}>"


def _sender(author: User | None) -> str:
    if author is None or is_system_actor(author):
        return "SHISO"
    return f"{access.person_name(author)} (SHISO)"


def _content(mail: OutgoingMail, api: Any, message: Message, person: User) -> queue.Content:
    name = _record_name(api, message, person)
    text = _text(message)
    files, links, why_links = _files(message, text)
    headline = HEADLINES[Message.Kind(message.kind)]
    values = {
        **SENTENCES,
        "headline": headline.format(author=access.author_name(message.author), record=name),
        "text": text,
        "see_change": SEE_CHANGE if message.kind == Message.Kind.TRACKING else "",
        "url": f"{settings.SHISO_BASE_URL}{declarations()[api.model].route}/{message.record_id}",
        "preferences": f"{settings.SHISO_BASE_URL}/preferences",
        "links": links,
        "why_links": why_links,
    }
    thread = _thread_id(message)
    headers = {
        "In-Reply-To": thread,
        "References": thread,
        "Auto-Submitted": "auto-generated",
        "X-Auto-Response-Suppress": "All",
    }
    return queue.Content(
        subject=name,
        text=render_to_string("mail/notification.txt", values),
        to=person.email,
        headers=headers,
        html=render_to_string("mail/notification.html", values),
        sender=_sender(message.author),
        files=files,
    )
