# ruff: noqa: E501
"""M06-3 helpers. Every name the brief does not spell out is fixed here, once, so the builder has
one place to read the interface the tests assume (as `monitoring_helpers.py` does for M06-2).

Modules (all under `platform/monitoring/`, imported lazily so each test fails on its own):
- `evaluator.evaluate(now)`: one pass of the scheduled job (the management command
  `monitoring_evaluate` calls it with `timezone.now()`). It judges the COMPLETE minutes before
  `now`'s own minute: the sample of `now`'s minute may not have arrived yet.
- `dispatch.dispatch(incident, kind)` with `kind` in `opened`, `reminder`, `recovered`; for each
  recipient it calls the module-level `dispatch.send(recipient, incident, kind)` (a no-op until
  M06-5 replaces it with the channel contract). Tests replace `send`. A `send` that raises never
  stops `dispatch` or the evaluator.
- `recipients.recipients_for(incident) -> list[User]`.
- `schedule_runs.last_success(job_id) -> datetime | None`: the last good run of a scheduled job
  (DAT-4); the evaluator reads the jobs from `base.scheduling.declared()`. None means unknown.
- `retention`: the command `monitoring_prune_incidents`.

Models (app `monitoring`):
- `AlertRule`: `event_type` (unique key), `label`, `metric`, `comparator` (`gt`, `lt`, ...),
  `default_threshold`, `threshold`, `default_severity`, `severity` (`info`, `warning`, `critical`),
  `failed_samples`, `good_samples`, `holdable`.
- `Incident`: `rule`, `environment` (null), `host` (null), `state` (`open`, `acknowledged`,
  `recovered`), `severity`, `subject`, `count`, `opened_at`, `last_seen_at`, `last_sent_at` (null),
  `acknowledged_by`, `acknowledged_at`, `acknowledged_note`, `recovered_at`, `during_maintenance`.
  A host or platform incident has no environment; a platform one has no host either.
- `MaintenanceWindow`: `environment` or `project` (one of them), `starts_at`, `ends_at`, `reason`,
  `created_by`.
- `AlertMute`: `user`, and `environment` or `project`.

Event type keys: service_down, endpoint_failing, business_check_failing, agent_offline,
disk_usage_high, database_size_high, operation_failed, schedule_stale (DAT-4),
disk_full_forecast (DAT-15). Settings: `monitoring.reminder_interval_hours` (4),
`monitoring.incident_retention_days` (455, minimum 365).

Judging a sample: a row that is MISSING for a minute counts as failed (a silent agent cannot hide
an outage) and never as good. A NULL value inside a row that did arrive means "not measured": it is
neither failed nor good for that rule, so a service_down test does not also open `endpoint_failing`.
Only the sample's `received_at` minute counts, never the agent's own clock.

Platform rules differ in three ways, all deliberate: `database_size_high` reads the newest hourly
platform sample (`platform.database_bytes`, written once an hour by `database_size.py`) against
the EXISTING setting `monitoring.database_size_limit_mb`, counts evaluator passes, not minute
rows, and treats minutes with no row as not failed. `schedule_stale` and `disk_full_forecast` are
age and trend checks over `schedule_runs.last_success` and the last 24 hours of disk samples;
the `threshold` of `disk_full_forecast` is days, that of `schedule_stale` is missed runs, counted in
the `every` of each job of `base.scheduling.declared()`. `operation_failed` has no test (see report).
"""

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from importlib import import_module
from types import SimpleNamespace
from typing import Any

from django.apps import apps
from django.db import connection
from django.utils import timezone

from base.tests.invitations_grants_helpers import make_admin
from monitoring.ingest import environment_uuid
from monitoring.models.metric import SubjectKind

from .monitoring_helpers import (
    NIL,
    RAW,
    host_position,
    probe_position,
    probe_slot,
    query,
    run_partitions,
)

UTC = UTC
NOW = datetime.now(UTC).replace(second=0, microsecond=0)
T0 = NOW - timedelta(hours=10)  # minute 0 of every scenario: far enough back for 4 h of samples
HEALTHY = {"state": 1, "http_status": 200}
DOWN = {"state": 0}


def mod(name: str) -> Any:
    return import_module(f"monitoring.{name}")


def model(name: str) -> Any:
    return apps.get_model("monitoring", name)


def minute(i: int) -> datetime:
    return T0 + timedelta(minutes=i)


def prepare(earliest: datetime | None = None) -> None:
    run_partitions(earliest or T0 - timedelta(days=2))
    run_partitions(NOW)


def put_row(
    kind: int,
    subject: Any,
    when: datetime,
    values: list[float | None],
    agent_at: datetime | None = None,
) -> None:
    query(
        f"INSERT INTO {RAW} (subject_kind, subject_id, received_at, agent_at, layout, v) "
        "VALUES (%s, %s, %s, %s, 1, %s) ON CONFLICT DO NOTHING",
        kind, str(subject), when, agent_at or when, values,
    )  # fmt: skip


def array(positions: dict[int, float]) -> list[float | None]:
    cells: list[float | None] = [None] * (max(positions) + 1)
    for position, value in positions.items():
        cells[position] = float(value)  # psycopg refuses a mixed int and float list
    return cells


def put_env(environment: Any, i: int, **named: Any) -> None:
    """The environment's row for minute `i`: `state`, `http_status`, ...; `agent_at` is the agent clock."""
    agent_at: datetime | None = named.pop("agent_at", None)
    cells = array({probe_position(0, name): value for name, value in named.items()})
    put_row(SubjectKind.ENVIRONMENT, environment_uuid(environment.pk), minute(i), cells, agent_at)


def put_host(agent: Any, i: int, **named: float) -> None:
    cells = array({host_position(name): value for name, value in named.items()})
    put_row(SubjectKind.HOST, agent.pk, minute(i), cells)


def put_platform(i: int, database_bytes: float) -> None:
    from monitoring import catalogue

    position = catalogue.positions(SubjectKind.PLATFORM)["platform.database_bytes"]
    put_row(SubjectKind.PLATFORM, NIL, minute(i), array({position: database_bytes}))


def monitored(world: SimpleNamespace, key: str = "A1-stg", history: int = 6) -> Any:
    """An environment with a probe slot and `history` healthy minutes before minute 0."""
    prepare()
    environment = world.envs[key]
    probe_slot(environment, f"e{environment.pk}", 0)
    for i in range(-history, 0):
        put_env(environment, i, **HEALTHY)
    return environment


def evaluate_at(i: int) -> None:
    """The evaluator, early in minute `i + 1`: it sees minutes up to `i`."""
    mod("evaluator").evaluate(minute(i + 1) + timedelta(seconds=5))


def tick(environment: Any, i: int, values: Mapping[str, float] | None) -> None:
    """The sample of minute `i` (none if `values` is None: a silent agent), then the evaluator."""
    if values is not None:
        put_env(environment, i, **values)
    evaluate_at(i)


def record_sends(monkeypatch: Any) -> list[tuple[str, str, str]]:
    """Replace `dispatch.send`; each call is (recipient username, event type, kind)."""
    calls: list[tuple[str, str, str]] = []

    def send(recipient: Any, incident: Any, kind: str) -> None:
        calls.append((recipient.username, incident.rule.event_type, kind))

    monkeypatch.setattr(mod("dispatch"), "send", send)
    return calls


def kinds(calls: list[tuple[str, str, str]], event_type: str = "service_down") -> list[str]:
    return [kind for _, event, kind in calls if event == event_type]


def incidents(event_type: str | None = None, **where: Any) -> Any:
    found = model("Incident").objects.filter(**where)
    return found.filter(rule__event_type=event_type) if event_type else found


def the_incident(event_type: str = "service_down") -> Any:
    return incidents(event_type).get()


def rule(event_type: str) -> Any:
    return model("AlertRule").objects.get(event_type=event_type)


def pager() -> Any:
    """The one person who receives everything: an administrator."""
    return make_admin("pager")


def make_incident(
    *, environment: Any = None, host: Any = None, event_type: str = "service_down", **fields: Any
) -> Any:
    found = rule(event_type)
    now = timezone.now()
    values: dict[str, Any] = {
        "state": "open", "severity": found.severity, "subject": f"{event_type} test",
        "count": 3, "opened_at": now, "last_seen_at": now,
    }  # fmt: skip
    return model("Incident").objects.create(
        rule=found, environment=environment, host=host, **{**values, **fields}
    )


def xmin(table: str = "monitoring_incident") -> list[Any]:
    """Row versions: a row that was updated, even to the same values, gets a new one."""
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT id, xmin::text FROM {table} ORDER BY id")
        return list(cursor.fetchall())
