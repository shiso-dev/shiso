"""Retention of the account tables that grow with use (decisions 0170 point 10, 0178 point 2).

Sessions go when they expire, with allauth's list of them (`UserSession`); each run is frequent, so
it writes no audit row.

Every other row that can expire, be used or be revoked goes `base.token_retention_days` (30) after
it stops being usable, by one rule over every model that declares `pruned_when_unusable = True`
(tokens, links, trusted browsers: each model says so itself): the oldest of its
`expires_at`, `used_at` and `revoked_at` that it has. A late click on an old link still says
"expired" meanwhile. Allauth's `EmailConfirmation` has none of those fields: it stops being usable
at `sent` plus the confirmation lifetime. The audit trail keeps the record of what happened.
"""

from collections import Counter
from datetime import datetime, timedelta

from allauth.account import app_settings as allauth_settings
from allauth.account.models import EmailConfirmation
from allauth.usersessions.models import UserSession
from django.apps import apps
from django.contrib.sessions.models import Session
from django.core.exceptions import ImproperlyConfigured
from django.db import models
from django.utils import timezone

from base import retention

EXPIRED_ROWS_ACTION = "retention.expired_rows_pruned"
STOPPED_BY = ("expires_at", "used_at", "revoked_at")


def prune_sessions(
    *, batch_size: int = retention.BATCH_SIZE, dry_run: bool = False, now: datetime | None = None
) -> int:
    old = Session.objects.filter(expire_date__lt=now or timezone.now())
    if dry_run:
        return old.count()
    count = retention.delete_in_batches(old, batch_size)
    # allauth's list rows (`UserSession`) go with their session
    live = Session.objects.filter(session_key=models.OuterRef("session_key"))
    UserSession.objects.filter(~models.Exists(live)).delete()
    return count


def expired_rows(cutoff: datetime) -> dict[str, models.QuerySet[models.Model]]:
    """Table -> its rows that stopped being usable before `cutoff`, for every declaring model."""
    rows: dict[str, models.QuerySet[models.Model]] = {}
    for model in apps.get_models():
        if getattr(model, "pruned_when_unusable", False) and not model._meta.proxy:
            stopped = {f.name for f in model._meta.fields} & set(STOPPED_BY)
            if not stopped:  # an empty filter would delete every row
                raise ImproperlyConfigured(f"{model._meta.label} has no {STOPPED_BY} field")
            rows[model._meta.db_table] = model._default_manager.filter(
                models.Q(
                    *(models.Q(**{f"{name}__lt": cutoff}) for name in stopped), _connector="OR"
                )
            )
    lifetime = timedelta(days=allauth_settings.EMAIL_CONFIRMATION_EXPIRE_DAYS)
    rows[EmailConfirmation._meta.db_table] = EmailConfirmation.objects.filter(
        models.Q(sent__lt=cutoff - lifetime)
        | models.Q(sent__isnull=True, created__lt=cutoff - lifetime)
    )
    return rows


def prune_expired_rows(
    days: int,
    *,
    batch_size: int = retention.BATCH_SIZE,
    dry_run: bool = False,
    now: datetime | None = None,
) -> Counter[str]:
    cutoff = (now or timezone.now()) - timedelta(days=days)
    total: Counter[str] = Counter()
    for table, rows in expired_rows(cutoff).items():
        total[table] = rows.count() if dry_run else retention.delete_in_batches(rows, batch_size)
    total += Counter()  # drop the tables with nothing to delete
    if total and not dry_run:
        # one string: the audit detail keeps scalars only, so a dict of counts would be dropped
        tables = ", ".join(f"{table}: {count}" for table, count in sorted(total.items()))
        detail = {"tables": tables, "days": days, "cutoff": cutoff.isoformat()}
        retention.record(EXPIRED_ROWS_ACTION, "expired_row", detail)
    return total
