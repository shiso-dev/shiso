"""Which environments were stopped on purpose (no table: the operations and samples say it)."""

from collections.abc import Iterable
from datetime import datetime
from typing import cast

from django.db import connection

from base.tenancy.models import Environment
from fleet.operations import record_filters
from fleet.operations.models import Operation
from fleet.service_control import planning
from monitoring import catalogue, health
from monitoring.ingest import environment_uuid
from monitoring.models.metric import SubjectKind
from monitoring.models.probe_slot import ProbeSlot

STOP = "core.service.stop"
HTTP_ERROR = 400
SERVICE_ACTIONS = ("core.service.restart", "core.service.start", STOP)
# shortcut: a good sample older than this is not seen; an Odoo that ran again and went down has
# its incident, which is judged on, long before.
LOOKBACK_DAYS = 1


def _stopped_at(environment_id: int) -> datetime | None:
    """When the last of its Odoo services was stopped, if the last successful service operation
    of every one of them is a stop."""
    ends = []
    for runtime in planning.serving(environment_id):
        last = (
            Operation.objects.filter(
                record_filters.on_services([runtime]),
                state=Operation.State.SUCCEEDED,
                action_type__in=SERVICE_ACTIONS,
                finished_at__isnull=False,
            )
            .order_by("-finished_at")
            .values_list("action_type", "finished_at")
            .first()
        )
        if last is None or last[0] != STOP:
            return None
        ends.append(cast(datetime, last[1]))
    return max(ends, default=None)


def _seen_running(environment_id: int, since: datetime, until: datetime) -> bool:
    """A sample that the agent took after `since` says that the Odoo runs: its process does, or,
    for a probe that only asks over HTTP, it answers without an error."""
    slots = list(
        ProbeSlot.objects.filter(environment_id=environment_id).values_list("slot", flat=True)
    )
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT layout, v FROM monitoring_sample "
            "WHERE subject_kind = %s AND subject_id = %s AND agent_at > %s "
            "AND received_at > greatest(%s, %s - make_interval(days => %s)) "
            "AND received_at <= %s",
            [int(SubjectKind.ENVIRONMENT), environment_uuid(environment_id), since,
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


def planned_stops(environments: Iterable[Environment], now: datetime) -> set[int]:
    """The ids of those that are stopped on purpose: every adopted Odoo service that serves one
    was stopped last, and it was not seen running since."""
    stops = Operation.objects.filter(action_type=STOP, state=Operation.State.SUCCEEDED)
    if not stops.exists():  # so a pass where nothing was ever stopped costs one query
        return set()
    return {
        e.pk for e in environments if (at := _stopped_at(e.pk)) and not _seen_running(e.pk, at, now)
    }
