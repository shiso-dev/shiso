"""The email to the address an account had before its address was changed: the queue's source
`accounts.address_changed`. It is written at each attempt from the audit event of the change, which
Clear history leaves in place, and it holds no new address and no link."""

from datetime import UTC
from urllib.parse import urlsplit

from django.conf import settings

from base.audit.models import AuditEvent
from base.mail_server import queue
from base.mail_server.models import OutgoingMail

SOURCE = "accounts.address_changed"
NO_EVENT = "The audit log no longer holds this change."
SUBJECT = "Your SHISO email address was changed"
TEXT = """The email address of the SHISO account {username} was changed on {day} at {time} UTC \
by {name}.

Emails for this account now go to another address.

If you did not expect this change, tell a SHISO administrator.

SHISO at {host}. Replies to this email are not read.
"""


def _one_line(value: str) -> str:
    return " ".join(value.split())


def compose(mail: OutgoingMail) -> queue.Content | queue.Skip:
    """`to` stays empty: the row holds the old address, the person's record the new one."""
    event = AuditEvent.objects.select_related("actor").filter(pk=mail.source_id or 0).first()
    if event is None:
        return queue.Skip(NO_EVENT)
    actor = event.actor
    at = event.occurred_at.astimezone(UTC)
    text = TEXT.format(
        username=_one_line(event.detail.get("previous_username") or event.detail["username"]),
        day=f"{at.day} {at:%B %Y}",
        time=f"{at:%H:%M}",
        name=_one_line(actor.get_full_name() or actor.username) if actor else "System",
        host=urlsplit(settings.SHISO_BASE_URL).hostname,
    )
    return queue.Content(subject=SUBJECT, text=text, sender="SHISO")


def settled(mail: OutgoingMail) -> None:
    """No record shows what became of this email."""
