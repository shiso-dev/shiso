"""What each alert rule reads: its latest verdicts for every subject it judges, one for each
measurement of a server or environment, and one for each complete minute of everything else.

A verdict is `failed`, `good` or `unknown`. A metric that is not measured (a NULL, a row that
never carried it) is unknown: neither failed nor good for that rule. A measurement that never came
(`measurements`) is failed for the liveness metrics (`LIVENESS`), so a silent agent cannot hide an
outage; for any other metric it is unknown. Only the minute the platform received a sample counts,
never the agent's own clock (decision 0171).

Most rules read a catalogue metric (`probe.*`, `host.*`, `platform.*`) or a value derived from
two of them, or corrected by one (`DERIVED`). Four metrics are not rows: the runs a scheduled job
has missed (DAT-4), the days until a disk is full at its recent rate (DAT-15), and whether an
operation failed in the minute. An add-on's rule over a catalogue metric needs no code here.
"""

import math
import operator
import uuid
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from django.db import connection
from django.db.models import Q, QuerySet

from base import scheduling
from base.configuration.values import settings_value
from base.tenancy.models import Environment
from fleet.agents.models import Agent, Host
from fleet.agents.services import SAMPLE_DELAY, sample_intervals
from fleet.operations.models import Operation
from monitoring import catalogue, health, schedule_runs
from monitoring.ingest import environment_uuid
from monitoring.models import AlertRule, Incident, ProbeSlot
from monitoring.models.metric import SubjectKind
from monitoring.planned_stops import PROCESS_METRICS, planned_stops

FAILED, GOOD, UNKNOWN = "failed", "good", "unknown"
COMPARE = {"gt": operator.gt, "ge": operator.ge, "lt": operator.lt, "le": operator.le}
MINUTE = timedelta(minutes=1)
LOOKBACK = timedelta(days=1)  # a subject unheard of for this long is not judged, unless it is open
PLATFORM_HOLD = timedelta(hours=2)  # an hourly platform sample stands for the minutes after it
FORECAST_SPAN = timedelta(days=1)  # the disk's recent rate: its last 24 hours
FORECAST_MIN_SPAN = timedelta(hours=1)  # less than this is not a rate
NIL = uuid.UUID(int=0)
STALE_NAMES = 5  # job ids named in an incident's text
# shortcut: the two metrics for which silence is failure are listed here, not in the rule record;
# make it a field of the rule when an add-on needs another.
LIVENESS = {"probe.state", "host.uptime_s"}

Cells = dict[str, float | None]
# A subject, the times that were judged (oldest first) and the verdict of each.
Judged = list[tuple["Subject", list[datetime], list[str]]]
Memo = dict[Any, Any]  # what one evaluator pass fetched once for every rule


@dataclass(frozen=True)
class Subject:
    """What an incident is about: an environment, a server, or neither (the platform)."""

    name: str
    environment: Environment | None = None
    host: Host | None = None
    ids: tuple[uuid.UUID, ...] = ()  # the sample rows' subject ids
    slots: tuple[int, ...] = (0,)  # the probe slots of an environment
    detail: str = ""
    unknown_until: datetime | None = None  # what was sampled up to then says nothing

    @property
    def key(self) -> tuple[int | None, int | None]:
        return (
            self.environment.pk if self.environment else None,
            self.host.pk if self.host else None,
        )


def percent(part: str, whole: str) -> Callable[[Cells], float | None]:
    def value(cells: Cells) -> float | None:
        used, total = cells.get(part), cells.get(whole)
        return None if used is None or not total else used / total * 100

    return value


def database_limit_percent(cells: Cells) -> float | None:
    size = cells.get("platform.database_bytes")
    return (
        None
        if size is None
        else size / (int(settings_value("monitoring.database_size_limit_mb")) * 1024 * 1024) * 100
    )


def endpoint_status(cells: Cells) -> float | None:
    """The status as health reads it: no usable answer fails at any threshold, and a stopped
    process is the service rule's alert, not a second one of the endpoint."""
    # shortcut: looks at its own probe slot only, while health merges an environment's slots; the
    # platform names one probe per environment, so merge here when it names more.
    status = cells.get("probe.http_status")
    if status is None or cells.get("probe.state") not in (None, 1):
        return None
    return status if status >= health.HTTP_ANSWERED else math.inf


DERIVED: dict[str, Callable[[Cells], float | None]] = {
    "probe.http_status": endpoint_status,
    "host.disk_used_percent": percent("host.disk_used_bytes", "host.disk_total_bytes"),
    "platform.database_limit_percent": database_limit_percent,
}
KINDS = {
    "probe": SubjectKind.ENVIRONMENT,
    "host": SubjectKind.HOST,
    "platform": SubjectKind.PLATFORM,
}


def verdict(rule: AlertRule, value: float | None) -> str:
    if value is None:
        return UNKNOWN
    return FAILED if COMPARE[rule.comparator](value, rule.threshold) else GOOD


def combine(verdicts: Iterable[str]) -> str:
    found = set(verdicts)
    return FAILED if FAILED in found else GOOD if GOOD in found else UNKNOWN


def value_of(metric: str, cells: Cells) -> float | None:
    return DERIVED[metric](cells) if metric in DERIVED else cells.get(metric)


def sampled_ids(kind: SubjectKind, last: datetime) -> set[uuid.UUID]:
    """The subjects with a sample in the last day."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT DISTINCT subject_id FROM monitoring_sample "
            "WHERE subject_kind = %s AND received_at > %s AND received_at <= %s",
            [int(kind), last - LOOKBACK, last],
        )
        return {row[0] for row in cursor.fetchall()}


def fetch_rows(
    kind: SubjectKind, ids: Sequence[uuid.UUID], first: datetime, last: datetime
) -> dict[uuid.UUID, dict[datetime, tuple[int, list[float | None]]]]:
    rows: dict[uuid.UUID, dict[datetime, tuple[int, list[float | None]]]] = defaultdict(dict)
    if ids:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT subject_id, received_at, layout, v FROM monitoring_sample "
                "WHERE subject_kind = %s AND subject_id = ANY(%s) "
                "AND received_at >= %s AND received_at <= %s",
                [int(kind), list(ids), first, last],
            )
            for subject_id, received_at, layout, v in cursor.fetchall():
                rows[subject_id][received_at] = (layout, v)
    return rows


def row_cells(
    memo: Memo, kind: SubjectKind, layout: int, v: list[float | None], slot: int = 0
) -> Cells:
    """The catalogue key to value map of one row (one probe slot of an environment's row)."""
    if (kind, layout) not in memo:
        memo[kind, layout] = (catalogue.positions(kind, layout), catalogue.width(kind, layout))
    positions, width = memo[kind, layout]
    return {key: catalogue.at(v, slot * width + position) for key, position in positions.items()}


def environments(memo: Memo, last: datetime, extra: Iterable[Environment]) -> list[Subject]:
    if "environments" not in memo:
        ids = {i.int: i for i in sampled_ids(SubjectKind.ENVIRONMENT, last)}
        memo["environments"] = {e.pk: e for e in Environment.objects.filter(pk__in=ids)}
    found = {**memo["environments"], **{e.pk: e for e in extra}}
    slots: dict[int, list[int]] = defaultdict(list)
    for environment_id, slot in ProbeSlot.objects.filter(environment_id__in=found).values_list(
        "environment_id", "slot"
    ):
        slots[environment_id].append(slot)
    return [
        Subject(e.name, environment=e, ids=(environment_uuid(e.pk),), slots=tuple(slots[e.pk]))
        for e in found.values()
        if slots[e.pk]
    ]


def hosts(memo: Memo, last: datetime, extra: Iterable[Host]) -> list[Subject]:
    if "hosts" not in memo:
        memo["hosts"] = {
            a.pk: a
            for a in Agent.objects.filter(
                pk__in=sampled_ids(SubjectKind.HOST, last), revoked_at__isnull=True
            ).select_related("host")
        }
    agents = dict(memo["hosts"])
    agents.update(
        {
            a.pk: a
            for a in Agent.objects.filter(
                host__in=list(extra), revoked_at__isnull=True
            ).select_related("host")
        }
    )
    by_host: dict[int, list[Agent]] = defaultdict(list)
    for agent in agents.values():
        by_host[agent.host_id].append(agent)
    return [
        Subject(group[0].host.name, host=group[0].host, ids=tuple(a.pk for a in group))
        for group in by_host.values()
    ]


def measurements(
    received: list[datetime],
    first: datetime,
    last: datetime,
    interval: Callable[[datetime], timedelta],
) -> list[tuple[datetime, bool]]:
    """The measurements due from `first` to `last`: when each arrived (True), or when it was missed
    (False), which is one interval after the one before it plus the time a sample may be on its
    way. At 60 seconds, the shortest interval, that is each minute with or without a row."""
    found = []
    before = first - MINUTE  # nothing is known before the window, so nothing is missed there
    for at in [*received, last + MINUTE]:
        wait = interval(before) + min(interval(before) - MINUTE, SAMPLE_DELAY)
        due = before + math.ceil(wait / MINUTE) * MINUTE  # `received` holds whole minutes
        while due < at:
            found.append((due, False))
            due += interval(due)
        found.append((at, True))
        before = at
    return found[:-1]


def longest_interval(last: datetime, memo: Memo) -> timedelta:
    """An agent may still be in a longer wait from before a change (an hour at most)."""
    if "interval" not in memo:
        memo["interval"] = sample_intervals(last - LOOKBACK)
    found: timedelta = memo["interval"](last - timedelta(hours=2), last)
    return found


def has_next_measurement(rule: AlertRule) -> bool:
    """Whether an environment's rule is judged again by its next measurement. A failed operation
    is not: it happened once."""
    return KINDS.get(rule.metric.partition(".")[0]) == SubjectKind.ENVIRONMENT


def recovery_time(rules: Iterable[AlertRule], last: datetime, memo: Memo) -> timedelta:
    """The longest that an environment which is well again can take to recover: its good
    measurements in a row, the first one an interval after the last failed one."""
    needed = max((r.good_samples for r in rules if has_next_measurement(r)), default=0)
    return needed * longest_interval(last, memo) + SAMPLE_DELAY + MINUTE


def judge_rows(
    rule: AlertRule, kind: SubjectKind, subjects: list[Subject], minutes: list[datetime], memo: Memo
) -> Judged:
    """A rule over a catalogue metric: the latest measurements of each subject, as many as there
    are `minutes`. A measurement is a minute with a row (one per agent), or a missed one."""
    last, span = minutes[-1], len(minutes)
    every = longest_interval(last, memo)
    interval = memo["interval"]
    start = (last - (span + 1) * every - SAMPLE_DELAY).timestamp()
    # on a fixed grid, so that a long silence is not counted again in every pass
    first = datetime.fromtimestamp(start - start % every.total_seconds(), UTC)
    rows = fetch_rows(kind, [i for s in subjects for i in s.ids], first, last)
    silence = FAILED if rule.metric in LIVENESS else UNKNOWN
    judged: Judged = []
    for subject in subjects:
        received = sorted({at for i in subject.ids for at in rows[i]})
        moments = [at for at, _ in measurements(received, first, last, interval)][-span:]
        verdicts = []
        for moment in moments:
            found = [rows[i][moment] for i in subject.ids if moment in rows[i]]
            cells = [
                row_cells(memo, kind, layout, v, slot)
                for layout, v in found
                for slot in subject.slots
            ]
            verdicts.append(
                combine(verdict(rule, value_of(rule.metric, c)) for c in cells)
                if cells
                else silence
            )
        if subject.unknown_until:
            verdicts = _said_nothing(verdicts, moments, subject.unknown_until, interval)
        judged.append((subject, moments, verdicts))
    return judged


def _said_nothing(
    verdicts: list[str],
    moments: list[datetime],
    end: datetime,
    interval: Callable[[datetime], timedelta],
) -> list[str]:
    """Unknown up to `end`, and one interval longer for a sample that was late. Not dropped: a
    missing sample of the process counts as failed."""
    until = end + interval(end)
    return [UNKNOWN if at <= until else v for at, v in zip(moments, verdicts, strict=True)]


def judge_platform(rule: AlertRule, minutes: list[datetime], memo: Memo) -> Judged:
    """The platform sample is hourly: each minute reads the newest sample before it, within two
    hours; before any, it is unknown."""
    rows = fetch_rows(SubjectKind.PLATFORM, [NIL], minutes[0] - PLATFORM_HOLD, minutes[-1]).get(
        NIL, {}
    )
    verdicts = []
    for minute in minutes:
        stamps = [t for t in rows if minute - PLATFORM_HOLD <= t <= minute]
        if not stamps:
            verdicts.append(UNKNOWN)
            continue
        layout, v = rows[max(stamps)]
        verdicts.append(
            verdict(rule, value_of(rule.metric, row_cells(memo, SubjectKind.PLATFORM, layout, v)))
        )
    return [(Subject("Platform"), minutes, verdicts)]


def judge_schedules(rule: AlertRule, minutes: list[datetime], memo: Memo) -> Judged:
    """Each minute reads the most runs any declared job had missed then: the age of its last good
    run over its own interval (the one list of jobs, `base.scheduling.declared`)."""
    every = {job.id: job.every.total_seconds() for job in scheduling.declared() if job.enabled}
    known = {j: at for j in every if (at := schedule_runs.last_success(j)) is not None}

    def missed(job: str, now: datetime) -> float:
        return (now - known[job]).total_seconds() / every[job]

    verdicts = [
        verdict(rule, max(missed(job, minute) for job, at in known.items() if at <= minute))
        if any(at <= minute for at in known.values())
        else UNKNOWN
        for minute in minutes
    ]
    stale = sorted(job for job in known if missed(job, minutes[-1]) > rule.threshold)
    shown = ", ".join(stale[:STALE_NAMES]) + (
        f" and {len(stale) - STALE_NAMES} more" if len(stale) > STALE_NAMES else ""
    )
    return [(Subject("Scheduled jobs", detail=shown), minutes, verdicts)]


def days_to_full(points: list[tuple[datetime, float, float]]) -> float | None:
    """From the disk's samples (time, used, total): days until full at the least-squares rate;
    infinite when it does not grow; None when the samples span less than an hour."""
    if len(points) < 2 or points[-1][0] - points[0][0] < FORECAST_MIN_SPAN:
        return None
    days = [(t - points[0][0]).total_seconds() / 86400 for t, _, _ in points]
    used = [u for _, u, _ in points]
    mean_x, mean_y = sum(days) / len(days), sum(used) / len(used)
    spread = sum((x - mean_x) ** 2 for x in days)
    slope = sum((x - mean_x) * (y - mean_y) for x, y in zip(days, used, strict=True)) / spread
    _, now_used, total = points[-1]
    return 0.0 if now_used >= total else (total - now_used) / slope if slope > 0 else math.inf


def judge_forecast(
    rule: AlertRule, subjects: list[Subject], minutes: list[datetime], memo: Memo
) -> Judged:
    rows = fetch_rows(
        SubjectKind.HOST,
        [i for s in subjects for i in s.ids],
        minutes[0] - FORECAST_SPAN,
        minutes[-1],
    )
    judged: Judged = []
    for subject in subjects:
        points = []
        for i in subject.ids:
            for t, (layout, v) in rows[i].items():
                cells = row_cells(memo, SubjectKind.HOST, layout, v)
                used, total = cells["host.disk_used_bytes"], cells["host.disk_total_bytes"]
                if used is not None and total is not None:
                    points.append((t, used, total))
        points.sort()
        verdicts = [
            verdict(
                rule, days_to_full([p for p in points if minute - FORECAST_SPAN < p[0] <= minute])
            )
            for minute in minutes
        ]
        judged.append((subject, minutes, verdicts))
    return judged


def failed_operations() -> QuerySet[Operation]:
    """The failed operations the rule counts: those that nothing has ended."""
    return Operation.objects.filter(state=Operation.State.FAILED).exclude(Operation.ended())


def counted_by(incident: Incident) -> Q:
    """The operations of the minutes in which an "operation failed" incident saw its environment
    fail."""
    return Q(
        target_rows__target_environment_id=incident.environment_id,
        updated_at__gte=incident.opened_at,
        updated_at__lt=incident.last_seen_at + MINUTE,  # both are minutes the evaluator judged
    )


def judge_failed_operations(
    rule: AlertRule, minutes: list[datetime], extra: Iterable[Environment]
) -> Judged:
    """An environment's minute fails when an operation that targeted it ended failed in it."""
    failed: dict[int, set[datetime]] = defaultdict(set)
    found = (
        failed_operations()
        .filter(
            updated_at__gte=minutes[0],
            updated_at__lt=minutes[-1] + MINUTE,
            target_rows__target_environment__isnull=False,
        )
        .values_list("target_rows__target_environment_id", "updated_at")
    )
    for environment_id, at in found:
        failed[environment_id].add(at.replace(second=0, microsecond=0))
    environments = {e.pk: e for e in [*Environment.objects.filter(pk__in=failed), *extra]}
    return [
        (
            Subject(e.name, environment=e),
            minutes,
            [verdict(rule, float(minute in failed[e.pk])) for minute in minutes],
        )
        for e in environments.values()
    ]


def _after_planned_stops(
    memo: Memo, last: datetime, subjects: list[Subject], open_ones: list[Environment]
) -> list[Subject]:
    """An environment that was stopped on purpose is not judged, and after a start nothing from
    before its end is, unless this rule has an open incident for it: that one is judged as
    always."""
    if "planned_stops" not in memo:
        memo["planned_stops"] = planned_stops(memo["environments"].values(), last)
    stops = memo["planned_stops"]
    open_ids = {e.pk for e in open_ones}
    found = []
    for subject in subjects:
        pk = subject.environment.pk if subject.environment else None
        if pk is None or pk in open_ids:
            found.append(subject)
        elif pk not in stops.quiet:
            found.append(replace(subject, unknown_until=stops.before_start.get(pk)))
    return found


def judge(rule: AlertRule, minutes: list[datetime], active: Sequence[Any], memo: Memo) -> Judged:
    """The verdicts of `rule` for every subject it judges: those with recent samples, and those
    with an incident still open (so a subject that went silent is still followed to recovery)."""
    envs = [i.environment for i in active if i.environment]
    host_list = [i.host for i in active if i.host]
    match rule.metric:
        case "schedule.missed_runs":
            return judge_schedules(rule, minutes, memo)
        case "operation.failed":
            return judge_failed_operations(rule, minutes, envs)
        case "host.disk_full_days":
            return judge_forecast(rule, hosts(memo, minutes[-1], host_list), minutes, memo)
    kind = KINDS[rule.metric.partition(".")[0]]
    if kind == SubjectKind.PLATFORM:
        return judge_platform(rule, minutes, memo)
    subjects = (
        environments(memo, minutes[-1], envs)
        if kind == SubjectKind.ENVIRONMENT
        else hosts(memo, minutes[-1], host_list)
    )
    if rule.metric in PROCESS_METRICS:
        subjects = _after_planned_stops(memo, minutes[-1], subjects, envs)
    return judge_rows(rule, kind, subjects, minutes, memo)
