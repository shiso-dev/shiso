"""Read notifications go `mail.notification_retention_days` after they were read; unread ones stay.
Everything else in the chatter lives as long as its record (decision 0205); what outlived it goes
once a day."""

from collections import Counter
from datetime import timedelta
from typing import Any

from django.apps import apps
from django.db.models import CharField, Exists, OuterRef, QuerySet
from django.db.models.functions import Cast
from django.utils import timezone

from base import retention
from mail import attachments
from mail.models import Follower, Message, Notification

ACTION = "retention.notifications_pruned"
LEFTOVERS = "retention.chatter_leftovers_pruned"
FILE_AGE = timedelta(days=1)  # younger, it may be of a post that is being written


def prune_notifications(
    days: int, *, batch_size: int = retention.BATCH_SIZE, dry_run: bool = False
) -> int:
    cutoff = timezone.now() - timedelta(days=days)
    old = Notification.objects.filter(read_at__lt=cutoff)
    if dry_run:
        return old.count()
    count = retention.delete_in_batches(old, batch_size)
    if count:
        detail = {"count": count, "days": days, "cutoff": cutoff.isoformat()}
        retention.record(ACTION, "notification", detail)
    return count


def without_record(rows: QuerySet[Any]) -> list[QuerySet[Any]]:
    """The rows whose record is gone, for each model. A model that is not loaded keeps its rows:
    its module may come back, and its records are still in the database."""
    found = []
    for label in rows.order_by().values_list("model", flat=True).distinct():
        try:
            model = apps.get_model(label)
        except LookupError:
            continue
        keys = model._base_manager.annotate(_key=Cast("pk", CharField()))  # archived ones too
        records = keys.filter(_key=OuterRef("record_id"))
        found.append(rows.filter(~Exists(records), model=label))
    return found


def prune_leftovers(
    *, batch_size: int = retention.BATCH_SIZE, dry_run: bool = False
) -> Counter[str]:
    """What a record's deletion could not take along: the messages and followers of a post that was
    written at the same moment, and the files that a failed post or a deletion elsewhere left."""
    unused = attachments.unused(timezone.now() - FILE_AGE)  # first: it refuses without a filestore
    total = Counter(files=len(unused), messages=0, followers=0)
    for name, kind in (("messages", Message), ("followers", Follower)):

        def delete(ids: list[int], kind: Any = kind) -> int:
            kind.objects.filter(pk__in=ids).delete()
            return len(ids)

        for rows in without_record(kind._default_manager.all()):
            total[name] += (
                rows.count() if dry_run else retention.in_batches(rows, batch_size, delete)
            )
    if not dry_run:
        attachments.discard(unused)
        if total.total():
            retention.record(LEFTOVERS, "message", dict(total))
    return total
