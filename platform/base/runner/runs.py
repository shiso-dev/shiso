"""The last good run of each scheduled job (DAT-4). The workers record a run when it succeeds;
`last_success` is None for a job that never ran here (unknown, not stale). Kept in the cache table,
which may lose an entry: a lost one reads as unknown, never as an alarm."""

from datetime import datetime

from django.core.cache import cache
from django.utils import timezone

KEY = "monitoring:schedule-last-success:{}"


def record(job_id: str) -> None:
    cache.set(KEY.format(job_id), timezone.now(), timeout=None)


def last_success(job_id: str) -> datetime | None:
    found: datetime | None = cache.get(KEY.format(job_id))
    return found
