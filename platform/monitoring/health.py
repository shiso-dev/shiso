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
from typing import Any, cast

from django.db import connection
from django.db.models import IntegerField, Value
from django.utils import timezone

from base.accounts.authority import AuthorityContext
from base.configuration.values import settings_value
from base.tenancy.models import Environment
from base.view_engine import access
from base.view_engine.looks import look
from discovery.models import Resource
from discovery.observation import sample_stale_after
from fleet.agents.models import Agent, Host
from fleet.agents.services import host_status, is_live
from fleet.service_control import planning
from monitoring import catalogue
from monitoring.ingest import environment_uuid
from monitoring.models import AlertRule, Metric, ProbeSlot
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
    "required": [
        "status",
        "status_label",
        "look",
        "agent",
        "advice",
        "layers",
        "server",
        "tiles",
        "values",
        "charts",
    ],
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
                "stopped",
            ],
        },
        "status_label": {"type": "string"},
        "look": LOOK_SCHEMA,
        "advice": {
            "type": "string",
            "description": "What to do when there are no measurements to show; else empty.",
        },
        "server": {
            "type": "object",
            "nullable": True,
            "description": "On an environment, for whoever may open servers: whose values the "
            "tiles are. They count everything on that server.",
            "required": ["name", "href"],
            "properties": {"name": {"type": "string"}, "href": {"type": "string"}},
        },
        "servers": {
            "type": "array",
            "description": "On an environment with Odoo services on several servers: each server "
            "with its own values. Else absent.",
            "items": {
                "type": "object",
                "required": ["tiles", "values"],
                "properties": {
                    "name": {"type": "string"},
                    "href": {"type": "string"},
                    "service": {"type": "string"},
                    "tiles": {"type": "array", "items": {"type": "object"}},
                    "values": {"type": "array", "items": {"type": "object"}},
                },
            },
        },
        "tiles": {
            "type": "array",
            "description": "The newest values that matter, while the agent is heard from.",
            "items": {
                "type": "object",
                "required": ["key", "label"],
                "properties": {
                    "key": {"type": "string", "enum": ["cpu", "memory", "disk", "uptime"]},
                    "label": {"type": "string"},
                    "percent": {"type": "number"},
                    "used": {"type": "number", "description": "Bytes."},
                    "total": {"type": "number", "description": "Bytes."},
                    "since": NULLABLE_TIME,
                    "tone": {"type": "string"},
                    "limit": {
                        "type": "string",
                        "description": "The limit of the alert rule this value is over.",
                    },
                },
            },
        },
        "agent": {
            "type": "object",
            "required": ["connected"],
            "properties": {
                "connected": {"type": "boolean"},
                "last_seen": NULLABLE_TIME,
                "version": {"type": "string"},
            },
        },
        "layers": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["key", "label", "state", "look"],
                "properties": {
                    "key": {"type": "string"},
                    "label": {"type": "string"},
                    "state": {
                        "type": "string",
                        "enum": ["ok", "failed", "unknown", "off", "stopped"],
                    },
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
# (tone, icon, word) of each status and layer state, as `base.view_engine.looks` draws them.
STATUS_LOOKS = {
    "healthy": ("success", "check", "Healthy"),
    "service_stopped": ("danger", "cross", "Service stopped"),
    "odoo_hung": ("danger", "warning", "Odoo hung: running, but not answering"),
    "business_failed": ("danger", "cross", "Business check failed"),
    "agent_gone": ("danger", "cross", "Server offline"),
    "unknown": ("neutral", "unknown", "Not known yet"),
    "stopped": ("neutral", "circle-stop", "Stopped on purpose"),
}
FAILED = ("service_stopped", "odoo_hung", "business_failed")  # it does not answer
STATUS_WORDS = {status: word for status, (_, _, word) in STATUS_LOOKS.items()}
LAYER_LOOKS = {
    "ok": ("success", "check", "OK"),
    "failed": ("danger", "cross", "Failing"),
    "unknown": ("neutral", "unknown", "Unknown"),
    "off": ("neutral", "cross", "Off"),
    "stopped": ("neutral", "circle-stop", "Stopped"),
}
LAYERS = (("process", "Process"), ("endpoint", "Endpoint"), ("business", "Business check"))
OFFLINE = (
    "Check that the server is running and can reach SHISO, then restart the agent on it: "
    "sudo systemctl restart shiso-agent."
)
# What to do about a server without measurements, by the state a person is told of it.
ADVICE = {
    "pending": "This server has never connected. Run the install command on it as root; if its "
    "token has expired, revoke this server and add it again.",
    "offline": OFFLINE,
    "revoked": "Its agent may not connect any more. To use the server again, add it again.",
    "never_seen": "The agent has been installed and has not called yet. " + OFFLINE,
}
NO_READINGS = "No new readings: they arrive about once a minute while the agent runs."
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
            # one index read per subject, not the whole day of each
            "SELECT id, s.* FROM unnest(%s::uuid[]) AS id CROSS JOIN LATERAL ("
            "SELECT received_at, agent_at, layout, v FROM monitoring_sample "
            "WHERE subject_kind = %s AND subject_id = id AND received_at >= %s "
            "ORDER BY received_at DESC LIMIT 1) AS s",
            [ids, int(kind), now - LOOKBACK],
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


def _look(found: tuple[str, str, str]) -> dict[str, str]:
    tone, icon, label = found
    return {"label": label, "tone": tone, "icon": icon}


def _fresh(received_at: datetime, now: datetime) -> bool:
    return now - received_at <= sample_stale_after()


def _connected(
    agents: Iterable[Agent], host_ids: set[int], now: datetime
) -> tuple[bool, datetime | None]:
    """Connected when every server is heard from. When not, the last sign of life is that of the
    server that has been silent longest."""
    seen: dict[int, list[datetime]] = {host_id: [] for host_id in host_ids}
    live: set[int] = set()
    for agent in agents:
        if agent.revoked_at is None and agent.last_seen is not None:
            seen[agent.host_id].append(agent.last_seen)
            if is_live(agent.last_seen, now):
                live.add(agent.host_id)
    newest = {host_id: max(times, default=None) for host_id, times in seen.items()}
    gone = [newest[host_id] for host_id in host_ids - live]
    if gone:
        return False, None if None in gone else min(filter(None, gone))
    return bool(host_ids), max(filter(None, newest.values()), default=None)


def _version(agents: Sequence[Agent]) -> str:
    """Of the agent that was heard from last."""
    live = [(a.last_seen, a.agent_version) for a in agents if a.last_seen and not a.revoked_at]
    return max(live)[1] if live else ""


def _iso(moment: datetime | None) -> str | None:
    return moment.isoformat() if moment else None


def _tiles(
    row: Newest, cells: dict[str, float | None], rules: Sequence[AlertRule]
) -> list[dict[str, Any]]:
    """What a person looks at first. A bar takes the colour of an alert rule whose limit its value
    is over, as the rule stands now; without such a rule it stays plain."""
    from monitoring import readings  # it reads this module

    failed = [
        r
        for r in rules
        if readings.verdict(r, readings.value_of(r.metric, cells)) == readings.FAILED
    ]
    order = list(AlertRule.SEVERITY_LOOK)

    def over(prefix: str) -> dict[str, str]:
        found = [r for r in failed if r.metric.startswith(prefix)]
        if not found:
            return {}
        worst = max(found, key=lambda r: order.index(r.severity))
        return {"tone": AlertRule.SEVERITY_LOOK[worst.severity][0], "limit": worst.opens_when}

    tiles: list[dict[str, Any]] = []
    cpu = cells.get("host.cpu_permille")
    if cpu is not None:
        tiles.append({"key": "cpu", "label": "CPU load", "percent": cpu / 10, **over("host.cpu_")})
    for key, label, name in (("memory", "Memory", "mem"), ("disk", "Disk", "disk")):
        used, total = f"host.{name}_used_bytes", f"host.{name}_total_bytes"
        percent = readings.percent(used, total)(cells)
        if percent is not None:
            sizes = {"used": cells[used], "total": cells[total]}
            tile = {"key": key, "label": label, "percent": percent, **sizes}
            tiles.append(tile | over(f"host.{name}_"))
    uptime = cells.get("host.uptime_s")
    if uptime is not None:
        since = row.received_at - timedelta(seconds=uptime)
        tiles.append({"key": "uptime", "label": "Running since", "since": _iso(since)})
    return tiles


def _host_parts[K](groups: dict[K, set[int]], now: datetime) -> dict[K, dict[str, Any]]:
    """Agent connection, the server's values and its clock skew, for each group of servers (a
    server's own, or the servers an environment runs on). The queries run once for all groups."""
    wanted = {host_id for ids in groups.values() for host_id in ids}
    by_host: dict[int, list[Agent]] = {}
    for agent in Agent.objects.filter(host_id__in=wanted):
        by_host.setdefault(agent.host_id, []).append(agent)
    rows = newest_rows(SubjectKind.HOST, [a.pk for agents in by_host.values() for a in agents], now)
    rules = list(AlertRule.objects.filter(metric__startswith="host.")) if rows else []
    labels: dict[int, list[Metric]] = {}
    parts: dict[K, dict[str, Any]] = {}
    for key, host_ids in groups.items():
        agents = [a for host_id in host_ids for a in by_host.get(host_id, [])]
        connected, last_seen = _connected(agents, host_ids, now)
        newest = max((rows[a.pk] for a in agents if a.pk in rows), key=_received, default=None)
        part: dict[str, Any] = {
            "agent": {
                "connected": connected,
                "last_seen": _iso(last_seen),
                "version": _version(agents),
            },
            "advice": NO_READINGS if connected else OFFLINE,
            "tiles": [],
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
            if connected and _fresh(newest.received_at, now):
                cells = {m.key: catalogue.at(newest.v, m.position) for m in labels[newest.layout]}
                part.update(advice="", tiles=_tiles(newest, cells, rules))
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
        state = host_status(host)
        word = look("agents.Host", "card_status", state)
        if state != "enrolled":
            seen = part["agent"]["last_seen"] or state != "offline"
            part = {**part, "advice": ADVICE[state if seen else "never_seen"], "tiles": []}
        charts = [_chart(f"host:{host.pk}", key, labels) for key in HOST_CHARTS]
        result[host.pk] = {
            **part,
            "status": "healthy" if part["agent"]["connected"] else "agent_gone",
            "status_label": word["label"],  # a server reads the same word on every screen
            "look": word,
            "server": None,
            "layers": [],
            "charts": charts if state == "enrolled" and part["sampled_at"] else [],
        }
    return result


@dataclass
class Judged:
    """What health says of one environment, and what it was read from."""

    status: str
    states: dict[str, str]
    connection: dict[str, Any]
    hosts: set[int]
    shown: set[int]  # the servers whose values it reads: those of its Odoo services
    own: set[int]  # of those, the servers of its own Odoo, named before a shared one
    services: list[Any]  # the Odoo services that serve it
    stop: uuid.UUID | None  # the operation that stopped it on purpose
    row: Newest | None
    slots: list[ProbeSlot]


def _servers(
    ids: list[int],
) -> tuple[dict[int, set[int]], dict[int, set[int]], dict[int, set[int]], dict[int, list[Any]]]:
    """Of each environment: its servers, those of its Odoo (else the first), those of the Odoo
    services that are its own, and the services."""
    from monitoring.planned_stops import ever_stopped  # it reads this module

    hosts: dict[int, set[int]] = {pk: set() for pk in ids}
    odoo: dict[int, set[int]] = {pk: set() for pk in ids}
    services: dict[int, list[Any]] = {pk: [] for pk in ids}
    own: dict[int, set[int]] = {pk: set() for pk in ids}
    # one query: the environment's own resources (`served` empty) and the services that serve it
    stopped = ever_stopped()
    records = Resource.objects.filter(environment_id__in=ids, state=Resource.State.ADOPTED)
    records = records.annotate(served=Value(None, IntegerField()), ever_stopped=stopped)
    serving = planning.serving_of(ids).annotate(ever_stopped=stopped)
    for row in records.order_by().union(serving.order_by(), all=True):
        if row.served is None:
            env_id = cast(int, row.environment_id)  # the query filters by it
            hosts[env_id].add(row.host_id)
            if row.kind == "runtime":
                own[env_id].add(row.host_id)
                odoo[env_id].add(row.host_id)
        else:
            hosts[row.served].add(row.host_id)
            odoo[row.served].add(row.host_id)
            services[row.served].append(row)
    return hosts, {pk: odoo[pk] or set(sorted(hosts[pk])[:1]) for pk in ids}, own, services


def judged(environments: Sequence[Environment], now: datetime) -> dict[int, Judged]:
    """The status of each environment: the one judgement behind the Health tab, the list's column
    and the marks."""
    from monitoring.planned_stops import planned_stops  # it reads this module

    ids = [env.pk for env in environments]
    hosts, shown, own, services = _servers(ids)
    served = [service for found in services.values() for service in found]
    stops = planned_stops(environments, now, served).by
    rows = newest_rows(SubjectKind.ENVIRONMENT, [environment_uuid(pk) for pk in ids], now)
    slots: dict[int, list[ProbeSlot]] = {pk: [] for pk in ids}
    for slot in ProbeSlot.objects.filter(environment_id__in=ids).order_by("slot"):
        slots[slot.environment_id].append(slot)
    connection_of = _host_parts(shown, now)
    layouts = {
        layout: catalogue.positions(SubjectKind.ENVIRONMENT, layout)
        for layout in {row.layout for row in rows.values()}
    }  # read once for each layout, not for each environment
    result = {}
    for pk in ids:
        row = rows.get(environment_uuid(pk))
        states = layer_states(
            _probe_values(row, slots[pk], layouts[row.layout]) if row else [],
            row is not None and _fresh(row.received_at, now),
        )
        connected = connection_of[pk]["agent"]["connected"]
        status = status_of(connected, states) if hosts[pk] else "unknown"
        stop = stops.get(pk) if status != "agent_gone" else None
        if stop:  # not failing and not well: its Odoo does not run, as somebody wanted
            status, states = "stopped", {key: "off" for key in states} | {"process": "stopped"}
        result[pk] = Judged(
            status,
            states,
            connection_of[pk],
            hosts[pk],
            shown[pk],
            own[pk],
            services[pk],
            stop,
            row,
            slots[pk],
        )
    return result


def shown_hosts(found: dict[int, Judged]) -> dict[int, set[int]]:
    return {pk: one.shown for pk, one in found.items()}


def _each_server(found: dict[int, Judged], now: datetime) -> dict[tuple[int, int], dict[str, Any]]:
    return _host_parts({(pk, host): {host} for pk, one in found.items() for host in one.shown}, now)


def server_values(found: dict[int, Judged], now: datetime) -> dict[int, list[list[dict[str, Any]]]]:
    """The values of each server of each environment."""
    result: dict[int, list[list[dict[str, Any]]]] = {pk: [] for pk in found}
    for (pk, _), part in _each_server(found, now).items():
        result[pk].append(part["values"])
    return result


def _named(ctx: AuthorityContext | None, found: dict[int, Judged]) -> dict[tuple[int, int], str]:
    """The name of the Odoo service on a server of an environment: only where it is the one there,
    and the person may see it. A server runs one check per environment, which does not say which of
    two services it asked."""
    on: dict[tuple[int, int], list[Any]] = {}
    for pk, one in found.items():
        for service in one.services:
            on.setdefault((pk, service.host_id), []).append(service)
    single = {key: rows[0] for key, rows in on.items() if len(rows) == 1}
    if ctx is None or not single:
        return {}
    seen = access.load().scoped("discovery.Resource", ctx)
    visible = set(seen.filter(pk__in=[r.pk for r in single.values()]).values_list("pk", flat=True))
    return {
        key: service.name.removesuffix(".service")
        for key, service in single.items()
        if service.pk in visible
    }


def _layers(one: Judged, service: str) -> list[dict[str, Any]]:
    found = []
    for key, label in LAYERS:
        state = one.states[key]
        word = _look(LAYER_LOOKS[state])
        if state == "failed" and service:
            word["label"] = f"{word['label']} ({service})"
        found.append({"key": key, "label": label, "state": state, "look": word})
    return found


def _sections(
    pk: int,
    one: Judged,
    parts: dict[tuple[int, int], dict[str, Any]],
    names: dict[int, str],
    services: dict[tuple[int, int], str],
) -> list[dict[str, Any]]:
    result = []
    for host in sorted(one.shown, key=lambda h: (names.get(h, ""), h)):
        part = parts[pk, host]
        section: dict[str, Any] = {"tiles": part["tiles"], "values": part["values"]}
        if host in names:
            section |= {"name": names[host], "href": f"/hosts/{host}"}
        if (pk, host) in services:
            section["service"] = services[pk, host]
        result.append(section)
    return result


def _first_server(one: Judged, names: dict[int, str]) -> dict[str, str] | None:
    """The one server to name: that of the environment's own Odoo."""
    seen = sorted(one.shown & set(names), key=lambda h: (h not in one.own, names[h], h))
    return {"name": names[seen[0]], "href": f"/hosts/{seen[0]}"} if seen else None


def for_environments(
    environments: Sequence[Environment],
    *,
    servers: bool = False,
    ctx: AuthorityContext | None = None,
) -> dict[int, dict[str, Any]]:
    """`servers`: whether the person may open servers, and so reads the name of theirs. `ctx`:
    whose it is, to name the services that person may see."""
    now = timezone.now()
    found = judged(environments, now)
    labels = {m.key: m for m in Metric.objects.filter(key="probe.http_ms")}
    shown = shown_hosts(found)
    names: dict[int, str] = {}
    if servers:
        wanted = {pk for ids_of in shown.values() for pk in ids_of}
        names = dict(Host.objects.filter(pk__in=wanted).values_list("pk", "name"))
    values_of = _host_parts(shown, now)
    parts = _each_server({pk: one for pk, one in found.items() if len(one.shown) > 1}, now)
    services = _named(ctx, found)
    result = {}
    for env in environments:
        one = found[env.pk]
        part = {
            **one.connection,
            **{key: values_of[env.pk][key] for key in ("values", "tiles", "advice")},
        }
        if not one.hosts:
            part["advice"] = ""  # nothing says on which server it runs
        result[env.pk] = {
            **part,
            "status": one.status,
            "status_label": STATUS_WORDS[one.status],
            "look": _look(STATUS_LOOKS[one.status]),
            "server": _first_server(one, names),
            # one server and one service: whose layer fails is certain
            "layers": _layers(
                one,
                services.get((env.pk, next(iter(one.shown), 0)), "") if len(one.shown) == 1 else "",
            ),
            "probe_at": _iso(one.row.received_at) if one.row else None,
            "charts": [
                _chart(f"environment:{env.pk}", "probe.http_ms", labels, f"{slot.probe_id}.http_ms")
                for slot in one.slots
                if part["agent"]["connected"]
            ],
        }
        if len(one.shown) > 1:
            result[env.pk]["servers"] = _sections(env.pk, one, parts, names, services)
    return result


def _probe_values(
    row: Newest, slots: Sequence[ProbeSlot], positions: dict[str, int]
) -> list[dict[str, float | None]]:
    stride = max(positions.values(), default=-1) + 1
    names = {key.removeprefix("probe."): position for key, position in positions.items()}
    return [
        {
            name: catalogue.at(row.v, slot.slot * stride + position)
            for name, position in names.items()
        }
        for slot in slots
    ]
