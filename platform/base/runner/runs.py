"""The last good run of each scheduled job (DAT-4). The workers record a run when it succeeds;
`last_success` is None for a job that never ran here (unknown, not stale). Kept in the cache table,
which may lose an entry: a lost one reads as unknown, never as an alarm."""

from datetime import datetime

from django.core.cache import cache
from django.utils import timezone

KEY = "monitoring:schedule-last-success:{}"
ANY_JOB = "runner:any-job-last-success"


def record(job_id: str) -> None:
    now = timezone.now()
    cache.set_many({KEY.format(job_id): now, ANY_JOB: now}, timeout=None)


def last_success(job_id: str) -> datetime | None:
    found: datetime | None = cache.get(KEY.format(job_id))
    return found


def any_job_since() -> datetime:
    """When any job last ran well. Without an entry (none ever ran, or the cache lost it), or with
    one from a clock that ran ahead, the time counts from now on, and the entry is written: unknown
    is never an alarm."""
    now = timezone.now()
    since: datetime = cache.get_or_set(ANY_JOB, now, timeout=None) or now
    if since > now:
        cache.set(ANY_JOB, now, timeout=None)
        return now
    return since
