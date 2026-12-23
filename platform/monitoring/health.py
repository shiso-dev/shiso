"""The health of an environment or a server, read from its newest samples (Q2, decision 0170).

Three layers on an environment, each from the newest sample of the environment's probes: process
(`state`), endpoint (`http_status`, `tcp_ok`) and business (`check_ok`, off unless a probe reports
it). The agent connection (the heartbeat) and the server's own values are separate signals. A layer
with no sample in three intervals is "unknown", never "ok". The three failures differ: "service
stopped" (the process is not running), "Odoo hung" (it runs, the endpoint fails) and "agent gone"
(no heartbeat, so the server's values are old too)."""

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from django.db import connection
from django.utils import timezone

from base.configuration.values import settings_value
from base.tenancy.models import Environment
from discovery.models import Resource
from discovery.observation import sample_stale_after
from fleet.agents.models import Agent, Host
from fleet.agents.services import host_word, is_live
from monitoring import catalogue
from monitoring.ingest import environment_uuid
from monitoring.models import Metric, ProbeSlot
from monitoring.models.metric import SubjectKind

LOOKBACK = timedelta(days=1)  # how far back "the newest sample" is looked for
NULLABLE_TIME = {"type": "string", "format": "date-time", "nullable": True}
LOOK_SCHEMA = {
    "type": "object",
    "required": ["label", "tone", "icon"],
    "properties": {key: {"type": "string"} for key in ("label", "tone", "icon")},
}
SCHEMA = {
    "type": "object",
    "required": ["status", "status_label", "agent", "layers", "values", "charts"],
    "properties": {
        "status": {
            "type": "string",
            "enum": [
                "healthy",
                "service_stopped",
                "odoo_hung",
                "business_failed",
                "agent_gone",
                "unknown",
            ],
        },
        "status_label": {"type": "string"},
        "agent": {
            "type": "object",
            "required": ["connected"],
            "properties": {"connected": {"type": "boolean"}, "last_seen": NULLABLE_TIME},
        },
        "layers": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["key", "label", "state", "look"],
                "properties": {
                    "key": {"type": "string"},
                    "label": {"type": "string"},
                    "state": {"type": "string", "enum": ["ok", "failed", "unknown", "off"]},
                    "look": LOOK_SCHEMA,
                },
            },
        },
        "values": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["key", "label", "unit", "value"],
                "properties": {
                    "key": {"type": "string"},
                    "label": {"type": "string"},
                    "unit": {"type": "string"},
                    "value": {"type": "number"},
                },
            },
        },
        "sampled_at": NULLABLE_TIME,
        "probe_at": NULLABLE_TIME,
        "clock_skew_seconds": {"type": "integer", "nullable": True},
        "clock_skewed": {"type": "boolean"},
        "charts": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["subject", "metric", "label", "unit"],
                "properties": {
                    "subject": {"type": "string"},
                    "metric": {"type": "string"},
                    "label": {"type": "string"},
                    "unit": {"type": "string"},
                },
            },
        },
    },
}
# (tone, icon, word) of each health status and layer state, as `base.view_engine.looks` draws them.
STATUS_LOOKS = {
    "healthy": ("success", "check", "Healthy"),
    "service_stopped": ("danger", "cross", "Service stopped"),
    "odoo_hung": ("danger", "cross", "Odoo hung: running, but not answering"),
    "business_failed": ("danger", "cross", "Business check failed"),
    "agent_gone": ("danger", "cross", "Agent gone: no heartbeat"),
    "unknown": ("neutral", "unknown", "Not known yet"),
}
LAYER_LOOKS = {
    "ok": ("success", "check", "OK"),
    "failed": ("danger", "cross", "Failing"),
    "unknown": ("neutral", "unknown", "Unknown"),
    "off": ("neutral", "cross", "Off"),
}
LAYERS = (("process", "Process"), ("endpoint", "Endpoint"), ("business", "Business check"))
HOST_CHARTS = ("host.cpu_permille", "host.mem_used_bytes")
HTTP_ANSWERED = 200  # below it nothing usable came back: 0 is a time-out or a TLS error


@dataclass
class Newest:
    """The newest row of a subject."""

    received_at: datetime
    agent_at: datetime
    layout: int
    v: list[float | None]


def newest_rows(
    kind: SubjectKind, subjects: Iterable[uuid.UUID], now: datetime
) -> dict[uuid.UUID, Newest]:
    ids = list(subjects)
    if not ids:
        return {}
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT DISTINCT ON (subject_id) subject_id, received_at, agent_at, layout, v "
            "FROM monitoring_sample WHERE subject_kind = %s AND subject_id = ANY(%s) "
            "AND received_at >= %s ORDER BY subject_id, received_at DESC",
            [int(kind), ids, now - LOOKBACK],
        )
        return {row[0]: Newest(*row[1:]) for row in cursor.fetchall()}


def layer_states(slots: Sequence[dict[str, float | None]], fresh: bool) -> dict[str, str]:
    """The state of each layer from the newest values of each probe, by metric name."""
    process = [p["state"] for p in slots if p.get("state") is not None]
    endpoint = [
        HTTP_ANSWERED <= status < 400 for p in slots if (status := p.get("http_status")) is not None
    ] + [tcp == 1 for p in slots if (tcp := p.get("tcp_ok")) is not None]
    business = [check == 1 for p in slots if (check := p.get("check_ok")) is not None]
    return {
        "process": _state([v == 1 for v in process], fresh),
        "endpoint": _state(endpoint, fresh),
        "business": _state(business, fresh) if business else "off",
    }


def _state(checks: list[bool], fresh: bool) -> str:
    if not fresh or not checks:
        return "unknown"
    return "ok" if all(checks) else "failed"


def status_of(connected: bool, layers: dict[str, str]) -> str:
    if not connected:
        return "agent_gone"
    if layers["process"] == "failed":
        return "service_stopped"
    if layers["endpoint"] == "failed":
        return "odoo_hung" if layers["process"] == "ok" else "service_stopped"
    if layers["business"] == "failed":
        return "business_failed"
    return "healthy" if "ok" in (layers["process"], layers["endpoint"]) else "unknown"


def _look(looks: dict[str, tuple[str, str, str]], key: str) -> dict[str, str]:
    tone, icon, label = looks[key]
    return {"label": label, "tone": tone, "icon": icon}


def _fresh(received_at: datetime, now: datetime) -> bool:
    return now - received_at <= sample_stale_after()


def _connected(agents: Iterable[Agent], now: datetime) -> tuple[bool, datetime | None]:
    live = [a for a in agents if a.revoked_at is None]
    seen = [a.last_seen for a in live if a.last_seen is not None]
    return any(is_live(a.last_seen, now) for a in live), max(seen, default=None)


def _iso(moment: datetime | None) -> str | None:
    return moment.isoformat() if moment else None


def _host_parts[K](groups: dict[K, set[int]], now: datetime) -> dict[K, dict[str, Any]]:
    """Agent connection, the server's values and its clock skew, for each group of servers (a
    server's own, or the servers an environment runs on). The queries run once for all groups."""
    wanted = {host_id for ids in groups.values() for host_id in ids}
    by_host: dict[int, list[Agent]] = {}
    for agent in Agent.objects.filter(host_id__in=wanted):
        by_host.setdefault(agent.host_id, []).append(agent)
    rows = newest_rows(SubjectKind.HOST, [a.pk for agents in by_host.values() for a in agents], now)
    labels: dict[int, list[Metric]] = {}
    parts: dict[K, dict[str, Any]] = {}
    for key, host_ids in groups.items():
        agents = [a for host_id in host_ids for a in by_host.get(host_id, [])]
        connected, last_seen = _connected(agents, now)
        newest = max((rows[a.pk] for a in agents if a.pk in rows), key=_received, default=None)
        part: dict[str, Any] = {
            "agent": {"connected": connected, "last_seen": _iso(last_seen)},
            "values": [],
            "sampled_at": None,
            "clock_skew_seconds": None,
            "clock_skewed": False,
        }
        if newest is not None:
            if newest.layout not in labels:
                labels[newest.layout] = list(
                    Metric.objects.filter(
                        subject_kind=SubjectKind.HOST, layout=newest.layout
                    ).order_by("position")
                )
            skew = int(abs((newest.agent_at - newest.received_at).total_seconds()))
            part.update(
                sampled_at=_iso(newest.received_at),
                values=[
                    {"key": m.key, "label": m.label, "unit": m.unit, "value": value}
                    for m in labels[newest.layout]
                    if (value := catalogue.at(newest.v, m.position)) is not None
                ],
                clock_skew_seconds=skew,
                clock_skewed=skew > int(settings_value("monitoring.clock_skew_seconds")),
            )
        parts[key] = part
    return parts


def _received(row: Newest) -> datetime:
    return row.received_at


def _chart(
    subject: str, key: str, labels: dict[str, Metric], metric: str | None = None
) -> dict[str, str]:
    found = labels[key]
    return {"subject": subject, "metric": metric or key, "label": found.label, "unit": found.unit}


def for_hosts(hosts: Sequence[Host]) -> dict[int, dict[str, Any]]:
    now = timezone.now()
    labels = {m.key: m for m in Metric.objects.filter(key__in=HOST_CHARTS)}
    result: dict[int, dict[str, Any]] = {}
    parts = _host_parts({host.pk: {host.pk} for host in hosts}, now)
    for host in hosts:
        part = parts[host.pk]
        result[host.pk] = {
            **part,
            "status": "healthy" if part["agent"]["connected"] else "agent_gone",
            "status_label": host_word(host),  # a server reads the same word on every screen
            "layers": [],
            "charts": [_chart(f"host:{host.pk}", key, labels) for key in HOST_CHARTS],
        }
    return result


def for_environments(environments: Sequence[Environment]) -> dict[int, dict[str, Any]]:
    now = timezone.now()
    ids = [env.pk for env in environments]
    hosts: dict[int, set[int]] = {pk: set() for pk in ids}
    runtime: dict[int, int] = {}
    for env_id, host_id, kind in Resource.objects.filter(
        environment_id__in=ids, state=Resource.State.ADOPTED
    ).values_list("environment_id", "host_id", "kind"):
        hosts[env_id].add(host_id)
        if kind == "runtime":
            runtime[env_id] = host_id
    rows = newest_rows(SubjectKind.ENVIRONMENT, [environment_uuid(pk) for pk in ids], now)
    slots: dict[int, list[ProbeSlot]] = {pk: [] for pk in ids}
    for slot in ProbeSlot.objects.filter(environment_id__in=ids).order_by("slot"):
        slots[slot.environment_id].append(slot)
    labels = {m.key: m for m in Metric.objects.filter(key="probe.http_ms")}
    result = {}
    shown = {
        pk: {runtime[pk]} if pk in runtime else set(sorted(hosts[pk])[:1]) for pk in ids
    }  # the values of one server: the runtime's, else the first
    connection_of = _host_parts(hosts, now)
    values_of = _host_parts(shown, now)
    for env in environments:
        part = {**connection_of[env.pk], "values": values_of[env.pk]["values"]}
        row = rows.get(environment_uuid(env.pk))
        states = layer_states(
            _probe_values(row, slots[env.pk]) if row else [],
            row is not None and _fresh(row.received_at, now),
        )
        status = status_of(part["agent"]["connected"], states) if hosts[env.pk] else "unknown"
        result[env.pk] = {
            **part,
            "status": status,
            "status_label": STATUS_LOOKS[status][2],
            "layers": [
                {
                    "key": k,
                    "label": label,
                    "state": states[k],
                    "look": _look(LAYER_LOOKS, states[k]),
                }
                for k, label in LAYERS
            ],
            "probe_at": _iso(row.received_at) if row else None,
            "charts": [
                _chart(f"environment:{env.pk}", "probe.http_ms", labels, f"{slot.probe_id}.http_ms")
                for slot in slots[env.pk]
            ],
        }
    return result


def _probe_values(row: Newest, slots: Sequence[ProbeSlot]) -> list[dict[str, float | None]]:
    stride = catalogue.width(SubjectKind.ENVIRONMENT, row.layout)
    names = {
        key.removeprefix("probe."): position
        for key, position in catalogue.positions(SubjectKind.ENVIRONMENT, row.layout).items()
    }
    return [
        {
            name: catalogue.at(row.v, slot.slot * stride + position)
            for name, position in names.items()
        }
        for slot in slots
    ]
