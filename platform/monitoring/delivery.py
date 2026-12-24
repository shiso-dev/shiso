"""The every-minute job: send the due delivery rows, one at a time, as the system. Each row is
claimed (attempts raised, next attempt set) and committed BEFORE the send, so a worker that dies
mid-send never sends the same row again without a record; the retry then comes after the backoff.
A send never raises into the evaluator or an operation: a failure is a state of the row.

Sending is one row at a time, on purpose (one way to claim, one place a failure is recorded). The
worst delay is therefore a slow receiver: each attempt on it takes at most `total_seconds` (three
timeouts, 50 seconds at most), and the rows behind it wait that long. That is under a minute, the
shortest retry step, so a row is never due again while it is being sent. Rows never tried go
first, so failed ones do not hold them back. The schedule starts no second run beside a running
one: a run therefore takes no new row after RUN_SECONDS and leaves the rest to the next."""

import logging
from datetime import datetime, timedelta
from time import monotonic

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from base.audit.redaction import scrub_error_text
from base.configuration.values import settings_value
from monitoring import recipients
from monitoring.channels import contract
from monitoring.channels.contract import Message, SendResult
from monitoring.models import Delivery

log = logging.getLogger(__name__)
MAX_ERROR = 300
RUN_SECONDS = 60  # plus one send and the wait for a run: under the heartbeat's 3 minutes


DEFAULT_STEPS = [1, 5, 30, 120]


def retry_steps(raw: str) -> list[int]:
    """Whole minutes above zero, comma separated; ValueError says what is wrong."""
    parts = [part.strip() for part in raw.split(",")]
    if not all(part.isdigit() and int(part) > 0 for part in parts):
        raise ValueError("must be whole minutes above zero, separated by commas")
    return [int(part) for part in parts]


def check_retry_minutes(raw: str, record: object = None) -> None:
    retry_steps(raw)


def backoff(attempts: int) -> timedelta:
    """The wait after attempt number `attempts`: the steps in minutes, the last one repeating."""
    try:
        steps = retry_steps(str(settings_value("monitoring.delivery_retry_minutes")))
    except (
        ValueError
    ):  # the setting is checked when saved; a value that got in anyway cannot stop sending
        steps = DEFAULT_STEPS
    return timedelta(minutes=steps[min(attempts, len(steps)) - 1])


def plain(name: str) -> str:
    """A name as one line, without characters a reader does not see."""
    return " ".join("".join(c for c in name if c.isprintable() or c.isspace()).split())


def message_for(row: Delivery) -> Message:
    incident = row.incident
    environment = incident.environment
    # an environment's incident goes to its client's people, who are not told of servers
    host = None if environment else incident.host
    return Message(
        incident_id=str(incident.pk),
        kind=row.message_kind,
        severity=incident.severity,
        event_type=incident.rule.event_type,
        environment=plain(environment.name) if environment else "",
        project=plain(environment.project.name) if environment else "",
        link=f"{settings.SHISO_BASE_URL}/incidents/{incident.pk}",
        server=plain(host.name) if host else "",
    )


def claim(now: datetime) -> Delivery | None:
    with transaction.atomic():
        row = (
            Delivery.objects.select_for_update(skip_locked=True, of=("self",))
            .filter(state__in=(Delivery.State.QUEUED, Delivery.State.FAILED), channel__active=True)
            .filter(Q(next_attempt_at__isnull=True) | Q(next_attempt_at__lte=now))
            .select_related("channel", "incident__rule", "incident__environment__project")
            .select_related("incident__host")
            .select_related("recipient_user", "recipient")
            .order_by("attempts", "id")
            .first()
        )
        if row is None:
            return None
        row.attempts += 1
        row.next_attempt_at = now + backoff(row.attempts)
        row.save(update_fields=["attempts", "next_attempt_at"])
        return row


def attempt(row: Delivery) -> SendResult:
    kind = contract.kinds().get(row.channel.kind)
    if kind is None:
        return SendResult(ok=False, error=f"No channel kind {row.channel.kind!r} is installed.")
    token = contract.current_delivery_id.set(row.pk)
    try:
        return kind().send(message_for(row), row.channel, row.recipient_user or row.recipient)
    except Exception as exc:  # a kind must not raise, but one that does is a failed delivery
        return SendResult(ok=False, error=f"{type(exc).__name__}: {exc}")
    finally:
        contract.current_delivery_id.reset(token)


def skip(row: Delivery, reason: str) -> None:
    row.state, row.next_attempt_at = Delivery.State.SKIPPED, None
    row.last_error = scrub_error_text(reason)[:MAX_ERROR]
    row.save(update_fields=["state", "last_error", "next_attempt_at"])


def settle(row: Delivery, result: SendResult, now: datetime) -> None:
    if result.skipped:
        skip(row, result.error)
        return
    if result.ok:
        row.state, row.sent_at, row.last_error, row.next_attempt_at = "sent", now, "", None
    else:
        gave_up = row.attempts >= int(settings_value("monitoring.delivery_max_attempts"))
        row.state = Delivery.State.GAVE_UP if gave_up else Delivery.State.FAILED
        row.last_error = scrub_error_text(result.error)[:MAX_ERROR]
        row.next_attempt_at = None if gave_up else row.next_attempt_at
    row.save(update_fields=["state", "sent_at", "last_error", "next_attempt_at"])


def send_due(now: datetime | None = None) -> int:
    """Returns how many rows were tried. `now` is for tests: without it every row is claimed and
    settled at its own time, so a long run does not shorten a retry."""
    Delivery.objects.filter(
        state__in=(Delivery.State.QUEUED, Delivery.State.FAILED), channel__active=False
    ).update(state=Delivery.State.SKIPPED, next_attempt_at=None)
    tried, stop = 0, monotonic() + RUN_SECONDS
    while monotonic() < stop and (row := claim(now or timezone.now())) is not None:
        tried += 1
        if reason := recipients.skip_reason(row):
            skip(row, reason)
            continue
        settle(row, attempt(row), now or timezone.now())
    return tried
