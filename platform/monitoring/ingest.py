"""Store the samples of one heartbeat: one array row per subject per minute (decision 0171).

`record_heartbeat` has already checked the batch against sample.json. A key the catalogue does not
know is dropped and counted, never stored. The row's minute is the platform's receive time, so a
host with a wrong clock cannot hide an outage; the agent's own minute is kept for the skew only.
"""

import uuid
from collections import Counter
from datetime import UTC, datetime
from typing import Any

from django.db import connection

from fleet.agents.models import Agent
from monitoring import catalogue
from monitoring.models import ProbeSlot
from monitoring.models.metric import SubjectKind
from monitoring.probes import held_environments

Row = tuple[datetime, list[float | None]]  # the agent's minute, the values by position
INSERT = (
    "INSERT INTO monitoring_sample (subject_kind, subject_id, received_at, agent_at, layout, v) "
    "VALUES {values} ON CONFLICT DO NOTHING"
)


def minute_of(moment: datetime) -> datetime:
    return moment.astimezone(UTC).replace(second=0, microsecond=0)


def environment_uuid(environment_id: int) -> uuid.UUID:
    """The subject id of an environment: its integer key as a UUID (one column type for all)."""
    return uuid.UUID(int=environment_id)


def agent_minute(at_ms: int, fallback: datetime) -> datetime:
    try:
        return minute_of(datetime.fromtimestamp(at_ms / 1000, UTC))
    except (OverflowError, ValueError, OSError):  # sample.json allows times past year 9999
        return fallback


def slots_for(agent: Agent, probe_ids: set[str]) -> dict[str, tuple[int, int]]:
    """Probe id to (environment, slot), for the environments the agent's server holds (the ones
    `probes.probe_list` gave it). A probe id is the platform's own (`probes.py`), so it names one
    environment; any other id is refused and counted unknown."""
    return {
        probe_id: (environment_id, slot)
        for environment_id, probe_id, slot in ProbeSlot.objects.filter(
            probe_id__in=probe_ids, environment_id__in=held_environments(agent)
        ).values_list("environment_id", "probe_id", "slot")
    }


def store(agent: Agent, samples: list[dict[str, Any]], received_at: datetime) -> Counter[str]:
    """Insert the samples as rows; the first sample of a subject in a minute wins. Returns the
    counts: stored, duplicate, unknown (a key the catalogue lacks)."""
    counts: Counter[str] = Counter()
    minute = minute_of(received_at)
    host_positions = catalogue.positions(SubjectKind.HOST)
    probe_positions = {
        key.removeprefix("probe."): position
        for key, position in catalogue.positions(SubjectKind.ENVIRONMENT).items()
    }
    stride = catalogue.width(SubjectKind.ENVIRONMENT)
    slots = slots_for(
        agent,
        {key.split(".")[0] for s in samples for key in s["values"] if not key.startswith("host.")},
    )
    rows: dict[tuple[int, uuid.UUID], Row] = {}
    for sample in samples:
        taken: dict[tuple[int, uuid.UUID], list[float | None]] = {}
        for key, value in sample["values"].items():
            placed = _place(agent, key, host_positions, probe_positions, stride, slots)
            if placed is None:
                counts["unknown"] += 1
                continue
            subject, position = placed
            cells = taken.setdefault(subject, [])
            cells.extend([None] * (position + 1 - len(cells)))
            cells[position] = value
        at = agent_minute(sample["at_ms"], minute)
        for subject, cells in taken.items():
            if subject in rows:
                counts["duplicate"] += 1
            else:
                rows[subject] = (at, cells)
    if rows:
        counts["stored"] = _insert(rows, minute)
        counts["duplicate"] += len(rows) - counts["stored"]
    return counts


def _place(
    agent: Agent,
    key: str,
    host_positions: dict[str, int],
    probe_positions: dict[str, int],
    stride: int,
    slots: dict[str, tuple[int, int]],
) -> tuple[tuple[int, uuid.UUID], int] | None:
    """The subject and array position of a sample key, or None when the catalogue lacks it."""
    owner, _, name = key.partition(".")
    if owner == "host":
        position = host_positions.get(key)
        return None if position is None else ((SubjectKind.HOST, agent.pk), position)
    slot = slots.get(owner)
    position = probe_positions.get(name)
    if slot is None or position is None:
        return None
    environment_id, index = slot
    return (SubjectKind.ENVIRONMENT, environment_uuid(environment_id)), index * stride + position


def _insert(rows: dict[tuple[int, uuid.UUID], Row], minute: datetime) -> int:
    params: list[Any] = []
    for (kind, subject), (agent_at, cells) in rows.items():
        params += [int(kind), subject, minute, agent_at, catalogue.LAYOUT, cells]
    values = ", ".join(["(%s, %s, %s, %s, %s, %s::real[])"] * len(rows))
    with connection.cursor() as cursor:
        cursor.execute(INSERT.format(values=values), params)
        return int(cursor.rowcount)
