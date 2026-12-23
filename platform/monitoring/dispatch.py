"""The one call the evaluator makes to tell people (M06-3, channels M06-5). It sends nothing: it
writes one delivery row for each recipient and channel, in the caller's transaction, and returns.
`delivery.send_due` sends them. A recipient whose rows cannot be written never stops the others."""

import logging

from django.db import transaction

from base.accounts.models import User
from monitoring import recipients
from monitoring.channels import contract
from monitoring.models import AlertRecipient, Channel, Delivery, Incident

log = logging.getLogger(__name__)
KINDS = ("opened", "reminder", "recovered")


def send(recipient: User, incident: Incident, kind: str) -> None:
    """Queue `kind` for one person on every active channel that tells people one by one."""
    for channel in Channel.objects.filter(active=True):
        if (kind_class := contract.kinds().get(channel.kind)) and kind_class.per_person:
            Delivery.objects.create(
                channel=channel, incident=incident, message_kind=kind, recipient_user=recipient
            )


def extra_recipients(incident: Incident) -> list[AlertRecipient]:
    return list(
        AlertRecipient.objects.filter(recipients.extra_scope(incident)).select_related("channel")
    )


def queue_extra(recipient: AlertRecipient, incident: Incident, kind: str) -> None:
    if recipient.channel is not None:
        channels = [recipient.channel] if recipient.channel.active else []
    else:
        channels = [
            c
            for c in Channel.objects.filter(active=True)
            if (k := contract.kinds().get(c.kind)) and k.takes_address
        ]
    for channel in channels:
        Delivery.objects.create(
            channel=channel, incident=incident, message_kind=kind, recipient=recipient
        )


def dispatch(incident: Incident, kind: str) -> None:
    if kind not in KINDS:
        raise ValueError(f"unknown kind {kind!r}; one of {', '.join(KINDS)}")
    for person in recipients.recipients_for(incident):
        try:
            with transaction.atomic():
                send(person, incident, kind)
        except Exception:
            log.exception(
                "alert %s for incident %s failed for user %s", kind, incident.pk, person.pk
            )
    for extra in extra_recipients(incident):
        try:
            with transaction.atomic():
                queue_extra(extra, incident, kind)
        except Exception:
            log.exception(
                "alert %s for incident %s failed for recipient %s", kind, incident.pk, extra.pk
            )
