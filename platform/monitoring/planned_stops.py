"""Which environments were stopped on purpose, and up to when a start after it says nothing yet
(no table: the operations and samples say it)."""

import uuid
from collections import defaultdict
from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Any, NamedTuple, cast

from django.db import connection
from django.db.models import Exists, Q

from base.tenancy.models import Environment
from fleet.operations import record_filters, services
from fleet.operations.models import Operation, PlanRevision
from fleet.service_control import planning
from monitoring import catalogue, health
from monitoring.ingest import environment_uuid
from monitoring.models.incident import Incident
from monitoring.models.metric import SubjectKind
from monitoring.models.probe_slot import ProbeSlot

STARTS, STOP = ("core.service.restart", "core.service.start"), "core.service.stop"
SERVICE_ACTIONS = (*STARTS, STOP)
HTTP_ERROR = 400
# shortcut: a good sample older than this is not seen; an Odoo that ran again and went down has
# its incident, which is judged on, long before.
LOOKBACK_DAYS = 1
# what an Odoo that somebody stopped fails: no alarm for these while it is stopped on purpose
PROCESS_METRICS = {"probe.state", "probe.http_status", "probe.check_ok"}


class Stops(NamedTuple):
    quiet: set[int]  # stopped on purpose
    before_start: dict[int, datetime]  # the end of the first start that succeeded after such a stop
    by: dict[int, uuid.UUID]  # of the quiet ones: the operation that stopped the last of them


class Event(NamedTuple):
    at: datetime
    action: str
    succeeded: bool
    services: set[str]
    operation: uuid.UUID


def _events() -> list[Event]:
    """What says something, oldest first: each service operation that succeeded, and each start
    or restart that ran and came to another end."""
    done = Q(
        state=Operation.State.SUCCEEDED,
        action_type__in=SERVICE_ACTIONS,
        finished_at__isnull=False,
    )
    not_running = ~Q(state__in=services.RUNNING_STATES)
    ran = Q(action_type__in=STARTS, started_at__isnull=False) & not_running
    found = Operation.objects.filter(done | ran)
    rows = list(found.values_list("pk", "action_type", "state", "started_at", "finished_at"))
    plans = PlanRevision.objects.filter(operation__in=found.values("pk")).order_by("number")
    steps = dict(plans.values_list("operation_id", "content__effects"))  # the newest one stays
    return sorted(
        (
            Event(
                cast(datetime, finished or started),
                action,
                state == Operation.State.SUCCEEDED,
                {step["resource"] for step in steps.get(pk) or ()},
                pk,
            )
            for pk, action, state, started, finished in rows
        ),
        key=lambda event: event.at,
    )


def _history(
    events: list[Event], own: set[str], ran: Callable[[datetime, datetime], bool]
) -> tuple[Event | None, datetime | None]:
    """For the services of one environment: the stop since which all of them are stopped on
    purpose, and the end of the first start or restart that succeeded after the last such stop.
    `ran` says whether the environment was seen running between two moments: then the stops before
    are forgotten."""
    down: set[str] = set()
    since: Event | None = None
    border = None
    awaited = False
    for event in events:
        mine = event.services & own
        if not mine:
            continue
        if since and down == own and ran(since.at, event.at):
            down, since, awaited = set(), None, False  # somebody started it on the server
        if event.action == STOP:
            down |= mine
            if down == own:
                since, border, awaited = event, None, True
        else:
            down -= mine
            if awaited and event.succeeded:
                border, awaited = event.at, False
    return (since if down == own else None), border


def _seen_running(environment_id: int, since: datetime, until: datetime) -> bool:
    """A sample that was taken after `since` says that the Odoo runs: its process does, or, for a
    probe that only asks over HTTP, it answers without an error. Taken after it by the agent's
    clock, or so long after it that it cannot be a late one, whatever that clock says."""
    slots = list(
        ProbeSlot.objects.filter(environment_id=environment_id).values_list("slot", flat=True)
    )
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT layout, v FROM monitoring_sample "
            "WHERE subject_kind = %s AND subject_id = %s "
            "AND (agent_at > %s OR received_at > %s + interval '5 minutes') "
            "AND received_at > greatest(%s, %s - make_interval(days => %s)) "
            "AND received_at <= %s",
            [int(SubjectKind.ENVIRONMENT), environment_uuid(environment_id), since, since,
             since, until, LOOKBACK_DAYS, until],
        )  # fmt: skip
        rows = cursor.fetchall()
    for layout, v in rows:
        positions = catalogue.positions(SubjectKind.ENVIRONMENT, layout)
        width = catalogue.width(SubjectKind.ENVIRONMENT, layout)
        for slot in slots:
            state, status = (
                catalogue.at(v, slot * width + positions[key])
                for key in ("probe.state", "probe.http_status")
            )
            answers = status is not None and health.HTTP_ANSWERED <= status < HTTP_ERROR
            if state == 1 or (state is None and answers):
                return True
    return False


def _alarmed(environment_id: int, since: datetime, until: datetime) -> bool:
    """An alarm about its process that began after `since`: none begins while it is held quiet, so
    it ran again. It stays known when the samples that showed it are too old to look at."""
    return Incident.objects.filter(
        environment_id=environment_id,
        rule__metric__in=PROCESS_METRICS,
        opened_at__gt=since,
        opened_at__lte=until,
    ).exists()


def _ran(environment_id: int) -> Callable[[datetime, datetime], bool]:
    def ran(since: datetime, until: datetime) -> bool:
        return _alarmed(environment_id, since, until) or _seen_running(environment_id, since, until)

    return ran


def ever_stopped() -> Exists:
    """Whether any stop ever succeeded: asked in the same query as the services, so that a pass
    where nothing was ever stopped costs no query of its own."""
    return Exists(
        Operation.objects.filter(
            action_type=STOP, state=Operation.State.SUCCEEDED, finished_at__isnull=False
        )
    )


def planned_stops(
    environments: Iterable[Environment], now: datetime, services: Iterable[Any] | None = None
) -> Stops:
    """An environment is stopped on purpose when every adopted Odoo service that serves it was
    stopped last, and it was not seen running since. `services`: the rows of `serving_of` with
    `ever_stopped`, from a caller that has read them."""
    found = Stops(set(), {}, {})
    if services is None:
        ids = [e.pk for e in environments]
        services = planning.serving_of(ids).annotate(ever_stopped=ever_stopped())
    runtimes = list(services)
    if not any(runtime.ever_stopped for runtime in runtimes):
        return found
    events = _events()
    own: defaultdict[int, set[str]] = defaultdict(set)
    for runtime in runtimes:
        step = record_filters.step_of(runtime)  # a service without a name was never stopped
        own[runtime.served].add(step["resource"] if step else f"unnamed {runtime.pk}")
    for environment_id, names in own.items():
        ran = _ran(environment_id)
        since, border = _history(events, names, ran)
        if since and not ran(since.at, now):
            found.quiet.add(environment_id)
            found.by[environment_id] = since.operation
        elif border:
            found.before_start[environment_id] = border
    return found
