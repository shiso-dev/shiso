"""The one queue for outgoing email. A module registers a source at start-up (`register`): the
queue stores only who and when, and asks the source for the text at each attempt, so access and
the recipient are checked again every time.

`add` writes a row in the caller's transaction and the job `mail_send_queue` sends it. A caller
that already runs in a worker adds it with `attempts` (that attempt counted, the retry due later)
and calls `attempt` itself, after its commit.

Within a priority the addresses of each source take turns (the one tried longest ago first), so
many emails to one slow address do not hold up the others; after `ALERT_TURNS` alerts in a row one
other email goes through.

An attempt is counted and committed before the send, and the send holds no transaction: a worker
that dies leaves the count, and a slow mail server holds back nothing else."""

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from email.utils import make_msgid
from time import monotonic
from typing import Any
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import F, OuterRef, Q, Subquery
from django.utils import timezone

from base.audit.redaction import scrub_error_text
from base.configuration.values import settings_value
from base.mail_server import services
from base.mail_server.models import OutgoingMail
from base.mail_server.services import File as File

log = logging.getLogger(__name__)
ALERT, NORMAL = 1, 10  # priorities: an alert does not wait behind other email
ALERT_TURNS = 5  # alerts in a row before one other email goes: a flood does not stop it
RUN_SECONDS = 60  # a run takes no new row after this: under the heartbeat's 3 minutes
DEFAULT_STEPS = [1, 5, 30, 120]
LONGEST_STEP = 7 * 24 * 60  # minutes: a week
MAX_ERROR = 300
NOT_WRITTEN = "The email could not be written. The server log has the details."
NO_SOURCE = "Nothing can write this email any more."
BAD_ADDRESS = "The address is not one email address."
UNFINISHED = "Gave up: the last attempts did not finish."


@dataclass(frozen=True)
class Content:
    """One email as it is sent now. `to` blank: the row's address."""

    subject: str
    text: str
    to: str = ""
    headers: Mapping[str, str] = field(default_factory=dict)
    html: str = ""
    sender: str = ""  # the name shown beside the server's From address
    files: Sequence[File] = ()


@dataclass(frozen=True)
class Skip:
    """This email must not be sent, and why."""

    reason: str


@dataclass(frozen=True)
class Source:
    compose: Callable[[OutgoingMail], Content | Skip]
    settled: Callable[[OutgoingMail], None]  # told each result, in the transaction that stores it


_sources: dict[str, Source] = {}


def register(
    key: str,
    compose: Callable[[OutgoingMail], Content | Skip],
    settled: Callable[[OutgoingMail], None],
) -> None:
    _sources[key] = Source(compose, settled)


def unregister(key: str) -> None:
    _sources.pop(key, None)


def retry_steps(raw: str) -> list[int]:
    """Whole minutes, each from one to a week, comma separated; ValueError says what is wrong."""
    parts = [part.strip() for part in raw.split(",")]
    if not all(part.isdigit() and int(part) > 0 for part in parts):
        raise ValueError("must be whole minutes above zero, separated by commas")
    steps = [int(part) for part in parts]
    if max(steps) > LONGEST_STEP:
        raise ValueError(
            f"must be at most {LONGEST_STEP} minutes (a week) each, such as 1,5,30,120"
        )
    return steps


def check_retry_minutes(raw: str, record: object = None) -> None:
    retry_steps(raw)


def retry_warning() -> str:
    """Said on the setting's form while `backoff` uses the default instead of the value."""
    try:
        retry_steps(str(settings_value("base.mail_retry_minutes")))
    except ValueError as error:
        used = ",".join(map(str, DEFAULT_STEPS))
        return f"This value is not used, {used} counts instead: it {error}."
    return ""


def backoff(attempts: int) -> timedelta:
    """The wait after attempt number `attempts`: the steps in minutes, the last one repeating."""
    try:
        steps = retry_steps(str(settings_value("base.mail_retry_minutes")))
    except (
        ValueError
    ):  # the setting is checked when saved; a value that got in anyway cannot stop sending
        steps = DEFAULT_STEPS
    return timedelta(minutes=steps[min(attempts, len(steps)) - 1])


def is_due(now: datetime) -> Q:
    """Due, or waiting longer than any wait can be: set under a wrong clock or an older version.
    The hour is for clocks that differ a little between workers."""
    latest = now + timedelta(minutes=LONGEST_STEP, hours=1)
    return Q(next_attempt_at__lte=now) | Q(next_attempt_at__gt=latest)


def max_attempts() -> int:
    return int(settings_value("base.mail_max_attempts"))


def add(
    address: str,
    *,
    source: str = "",
    source_id: int | None = None,
    priority: int = NORMAL,
    attempts: int = 0,
    caused_by: int | None = None,
) -> OutgoingMail:
    """A new row, in the caller's transaction. With `attempts` it is taken: that many are counted,
    this one included, and the caller sends it with `attempt`."""
    now = timezone.now()
    host = urlsplit(settings.SHISO_BASE_URL).hostname
    return OutgoingMail.objects.create(
        address=address,
        source=source,
        source_id=source_id,
        priority=priority,
        caused_by=caused_by,
        attempts=attempts,
        next_attempt_at=now + backoff(attempts) if attempts else now,
        attempted_at=now if attempts else None,
        message_id=make_msgid(domain=host),
    )


def _alerts_had_their_turns() -> bool:
    tried = OutgoingMail.objects.filter(attempted_at__isnull=False).order_by("-attempted_at")
    latest = list(tried.values_list("priority", flat=True)[:ALERT_TURNS])
    return len(latest) == ALERT_TURNS and set(latest) == {ALERT}


def claim(now: datetime) -> OutgoingMail | None:
    """The next due row, its attempt counted and its retry set, committed."""
    with transaction.atomic():
        last_turn = OutgoingMail.objects.filter(
            source=OuterRef("source"), address=OuterRef("address"), attempted_at__isnull=False
        ).order_by("-attempted_at")
        due = (
            OutgoingMail.objects.select_for_update(skip_locked=True)
            .filter(is_due(now), state__in=OutgoingMail.WAITING)
            .annotate(last_turn=Subquery(last_turn.values("attempted_at")[:1]))
            .order_by("priority", F("last_turn").asc(nulls_first=True), "next_attempt_at", "id")
        )
        row = due.filter(priority__gt=ALERT).first() if _alerts_had_their_turns() else None
        row = row or due.first()
        if row is None:
            return None
        row.attempts += 1
        row.next_attempt_at = now + backoff(row.attempts)
        row.attempted_at = timezone.now()  # the order of the turns, so never a test's `now`
        row.save(update_fields=["attempts", "next_attempt_at", "attempted_at"])
        return row


def _composed(row: OutgoingMail) -> Content | Skip | services.Sent:
    if (source := _sources.get(row.source)) is None:
        return Skip(NO_SOURCE)
    try:
        return source.compose(row)
    except Exception as exc:  # one module's fault must not stop the queue; its words may be text
        log.error("Email %s could not be written: %s", row.pk, type(exc).__name__)
        return services.Sent(ok=False, error=NOT_WRITTEN)


def _one_line(value: str) -> str:
    return " ".join(value.split())


def _printable(value: str) -> str:
    """One line without control characters, for a name a person typed."""
    return _one_line("".join(c if c.isprintable() else " " for c in value))


def _send(row: OutgoingMail, content: Content) -> services.Sent | Skip:
    try:
        validate_email(row.address)
    except ValidationError:
        return Skip(BAD_ADDRESS)
    if (server := services.first_active()) is None:
        return services.Sent(ok=False, error=services.NO_SERVER)
    headers = {name: _one_line(value) for name, value in content.headers.items()}
    headers["Message-ID"] = row.message_id
    subject = _one_line(content.subject)
    extras: dict[str, Any] = {"html": content.html, "sender": _printable(content.sender)}
    extras["files"] = [f._replace(name=_one_line(f.name) or "file") for f in content.files]
    extras = {name: value for name, value in extras.items() if value}
    return services.deliver(server, row.address, subject, content.text, headers, **extras)


def attempt(row: OutgoingMail, content: Content | None = None) -> OutgoingMail:
    """Send a claimed row and store the result. `content`: from a caller with no source."""
    # no result was ever stored for the earlier ones: the worker died, or storing failed
    if row.source and row.attempts > max_attempts():
        return _settle(row, services.Sent(ok=False, error=UNFINISHED))
    found = content or _composed(row)
    if isinstance(found, Content):
        row.address = (found.to or row.address)[:254]
        try:
            found = _send(row, found)
        except Exception as exc:  # such as a password the vault cannot open: a failed attempt
            log.error("Email %s could not be sent: %s", row.pk, type(exc).__name__)
            found = services.Sent(ok=False, error=services.NOT_SENT)
    return _settle(row, found)


def _settle(claimed: OutgoingMail, result: services.Sent | Skip) -> OutgoingMail:
    with transaction.atomic():
        row = OutgoingMail.objects.select_for_update().filter(pk=claimed.pk).first()
        if row is None or row.state not in OutgoingMail.WAITING:
            return row or claimed  # removed meanwhile, or already final
        row.address = claimed.address
        if isinstance(result, Skip):
            row.state, error = OutgoingMail.State.SKIPPED, result.reason
        elif result.ok:
            row.state, error = OutgoingMail.State.SENT, ""
        elif row.source and row.attempts < max_attempts():
            row.state, error = OutgoingMail.State.FAILED, result.error
        else:  # without a source there is nothing to write it again
            row.state, error = OutgoingMail.State.GAVE_UP, result.error
        row.last_error = scrub_error_text(error)[:MAX_ERROR]
        if row.state != OutgoingMail.State.FAILED:
            row.next_attempt_at, row.stopped_at = None, timezone.now()
        row.save()
        tell(row)
        return row


def tell(row: OutgoingMail) -> None:
    """A source that fails to take the result must not undo it: a sent email would go again."""
    if source := _sources.get(row.source):
        try:
            with transaction.atomic():
                source.settled(row)
        except Exception as exc:
            log.error("Email %s: its result was not taken over: %s", row.pk, type(exc).__name__)


def send_due(now: datetime | None = None) -> int:
    """Returns how many rows were tried. `now` is for tests: without it every row is claimed at its
    own time, so a long run does not shorten a retry."""
    tried, stop = 0, monotonic() + RUN_SECONDS
    while monotonic() < stop and (row := claim(now or timezone.now())) is not None:
        attempt(row)
        tried += 1
    return tried
