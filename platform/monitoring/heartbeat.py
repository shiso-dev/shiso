"""The SHISO heartbeat (MR10, DAT-4): one signed webhook to an outside "dead man's switch" address,
sent only while the outbox and every scheduled job are healthy, so the outside service notices when
SHISO or its jobs stop. Off until `monitoring.heartbeat_channel` names a webhook channel."""

from datetime import datetime, timedelta

from django.utils import timezone

from base import scheduling
from base.configuration.values import settings_value
from fleet.operations.models import OutboxEvent
from monitoring import schedule_runs
from monitoring.channels import webhook
from monitoring.models import Channel

OUTBOX_STUCK_AFTER = timedelta(minutes=30)  # the dispatcher polls every few seconds
MISSED_RUNS = 3  # a job is stale after three of its own intervals (as the schedule_stale rule)


def _channel(name: str) -> Channel | None:
    return Channel.objects.filter(name=name, kind="webhook", active=True).first() if name else None


def check_channel(raw: str, record: object = None) -> None:
    if raw and _channel(raw) is None:
        raise ValueError("There is no active webhook channel with this name.")


def is_healthy() -> bool:
    now = timezone.now()
    if OutboxEvent.objects.filter(
        delivered_at__isnull=True, created_at__lt=now - OUTBOX_STUCK_AFTER
    ).exists():
        return False
    for job in scheduling.declared():
        if not job.enabled:
            continue  # switched off on purpose: its last run only gets older
        last = schedule_runs.last_success(job.id)  # None: never ran here, unknown, not stale
        if last is not None and now - last > MISSED_RUNS * job.every:
            return False
    return True


def send_heartbeat(now: datetime | None = None) -> bool:
    """Returns whether a heartbeat went out."""
    channel = _channel(str(settings_value("monitoring.heartbeat_channel")))
    if channel is None or not is_healthy():
        return False
    payload = {"type": "heartbeat", "sent_at": (now or timezone.now()).isoformat()}
    return webhook.post(channel, payload).ok
