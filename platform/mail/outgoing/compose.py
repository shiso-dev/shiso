"""The email of one notification, written at each attempt from the message as it is now, for the
person it goes to: the queue's source `mail.notification` (`base.mail_server.queue`).

It holds the author, the record's own name, the message's text and a link; never a tracked value
or the name of a linked record. Files are attached while the whole email stays under
`mail.email_max_mb`, else linked."""

from math import ceil
from typing import Any
from urllib.parse import urlsplit

from django.apps import apps
from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.files.storage import default_storage
from django.template.loader import render_to_string
from django.urls import reverse

from base.accounts.models import User
from base.configuration.values import settings_value
from base.mail_server import queue
from base.mail_server.models import OutgoingMail
from base.view_engine.registry import declarations
from mail import access, attachments, mention
from mail.models import Attachment, Message, Notification
from mail.outgoing import addresses

SOURCE = "mail.notification"
REMOVED = "The message was removed."
NO_CHATTER = "The record has no chatter any more."
SWITCHED_OFF = "This person is switched off."
NO_ADDRESS = "This person has no email address."
NO_ACCESS = "This person can no longer open the record."
HEADLINES = {
    Message.Kind.MESSAGE: "{author} wrote on {record}",
    Message.Kind.NOTE: "{author} added a note on {record}",
    Message.Kind.TRACKING: "{author} changed {record}",
}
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
    """The queue's row says what became of the email; nothing else shows it yet."""


def _refusal(api: Any, message: Message, person: User) -> str:
    if not person.is_active or person.is_archived:
        return SWITCHED_OFF
    if not person.email:
        return NO_ADDRESS
    return "" if access.readers(api, message.record_id, [person.pk]) else NO_ACCESS


def _record_name(record: Any, title: str) -> str:
    """The record's own name; its key where the name is only worked out for a page."""
    if isinstance(record, User):
        return access.person_name(record)
    return str(getattr(record, title, "") or record.pk)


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


def _files(message: Message, text: str) -> tuple[list[queue.File], list[dict[str, str]]]:
    """The files as they are attached, or else a link to each."""
    files = list(message.attachments.order_by("pk"))
    if _fits(files, text):
        try:
            return _read(files), []
        except OSError:  # this process does not see the filestore: a link still works
            pass
    links = [
        {
            "name": file.name,
            "url": settings.SHISO_BASE_URL
            + reverse("api-mail-attachment-download", args=[file.pk]),
        }
        for file in files
    ]
    return [], links


def _thread_id(record: Any) -> str:
    """One fixed id for a record, so that mail programs keep its emails together."""
    content_type = ContentType.objects.get_for_model(record).pk
    return f"<record.{content_type}.{record.pk}@{urlsplit(settings.SHISO_BASE_URL).hostname}>"


def _content(mail: OutgoingMail, api: Any, message: Message, person: User) -> queue.Content:
    declaration = declarations()[api.model]
    model = apps.get_model(api.model)
    record = model._base_manager.get(pk=message.record_id)  # `_refusal` found it
    name = f"{declaration.form.label} {_record_name(record, declaration.form.title)}"
    author = access.person_name(message.author) if message.author else "SHISO"
    domain = str(settings_value("mail.catchall_domain")).strip().lower()
    text = _text(message)
    files, links = _files(message, text)
    values = {
        "headline": HEADLINES[Message.Kind(message.kind)].format(author=author, record=name),
        "text": text,
        "url": f"{settings.SHISO_BASE_URL}{declaration.route}/{record.pk}",
        "record": name,
        "links": links,
        "answerable": bool(domain),
    }
    thread = _thread_id(record)
    headers = {
        "In-Reply-To": thread,
        "References": thread,
        "Auto-Submitted": "auto-generated",
        "X-Auto-Response-Suppress": "All",
    }
    envelope = ""
    if domain:
        kind = "note" if message.kind == Message.Kind.NOTE else "message"
        headers["Reply-To"] = addresses.reply_address(kind, record, person.pk, domain)
        envelope = addresses.bounce_address(mail.pk, domain)
    return queue.Content(
        subject=name,
        text=render_to_string("mail/notification.txt", values),
        to=person.email,
        headers=headers,
        html=render_to_string("mail/notification.html", values),
        envelope=envelope,
        files=files,
    )
