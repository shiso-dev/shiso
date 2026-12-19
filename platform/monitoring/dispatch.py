"""The one call the evaluator makes to tell people (M06-3). Channels are M06-5: until it replaces
`send`, nothing is sent. A recipient whose send fails never stops the others."""

import logging

from base.accounts.models import User
from monitoring import recipients
from monitoring.models import Incident

log = logging.getLogger(__name__)
KINDS = ("opened", "reminder", "recovered")


def send(recipient: User, incident: Incident, kind: str) -> None:
    """Replaced by the channel contract of M06-5."""


def dispatch(incident: Incident, kind: str) -> None:
    if kind not in KINDS:
        raise ValueError(f"unknown kind {kind!r}; one of {', '.join(KINDS)}")
    for recipient in recipients.recipients_for(incident):
        try:
            send(recipient, incident, kind)
        except Exception:
            log.exception(
                "alert %s for incident %s failed for user %s", kind, incident.pk, recipient.pk
            )
