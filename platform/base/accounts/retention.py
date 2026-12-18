"""Retention of the account tables that grow with use (decision 0170, point 10).

Sessions and trusted browsers go when they expire; each run is frequent, so neither writes an audit
row. A one-time token (`AccountToken`) and an API token (`ApiToken`) stay for
`base.token_retention_days` after they are used, revoked or expired, so that a late click on an old
link still says "expired", then go; each run writes an audit row.
"""

from datetime import datetime, timedelta

from django.contrib.sessions.models import Session
from django.db import models
from django.utils import timezone

from base.accounts.models import AccountToken, ApiToken, TrustedBrowser
from base.accounts.services import system_actor
from base.audit import services as audit

ACCOUNT_TOKENS_ACTION = "retention.account_tokens_pruned"
API_TOKENS_ACTION = "retention.api_tokens_pruned"


def _delete(old: models.QuerySet[models.Model], dry_run: bool) -> int:
    return old.count() if dry_run else old.delete()[0]


def _delete_and_record(
    old: models.QuerySet[models.Model],
    action: str,
    days: int,
    cutoff: datetime,
    dry_run: bool,
) -> int:
    count = _delete(old, dry_run)
    if count and not dry_run:
        audit.record(
            system_actor(),
            action,
            ("token", "prune"),
            detail={"count": count, "days": days, "cutoff": cutoff.isoformat()},
        )
    return count


def prune_sessions(*, dry_run: bool = False, now: datetime | None = None) -> int:
    return _delete(Session.objects.filter(expire_date__lt=now or timezone.now()), dry_run)


def prune_trusted_browsers(*, dry_run: bool = False, now: datetime | None = None) -> int:
    return _delete(TrustedBrowser.objects.filter(expires_at__lt=now or timezone.now()), dry_run)


def prune_account_tokens(days: int, *, dry_run: bool = False, now: datetime | None = None) -> int:
    cutoff = (now or timezone.now()) - timedelta(days=days)
    old = AccountToken.objects.filter(
        models.Q(used_at__lt=cutoff) | models.Q(expires_at__lt=cutoff)
    )
    return _delete_and_record(old, ACCOUNT_TOKENS_ACTION, days, cutoff, dry_run)


def prune_api_tokens(days: int, *, dry_run: bool = False, now: datetime | None = None) -> int:
    cutoff = (now or timezone.now()) - timedelta(days=days)
    old = ApiToken.objects.filter(models.Q(revoked_at__lt=cutoff) | models.Q(expires_at__lt=cutoff))
    return _delete_and_record(old, API_TOKENS_ACTION, days, cutoff, dry_run)
