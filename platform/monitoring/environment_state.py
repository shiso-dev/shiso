"""What is wrong with environments, as far as the person may read it: the one source of the list's
columns, the mark in the side list and the line under an environment's name."""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from django.db.models import Q, QuerySet
from django.db.models.functions import Coalesce
from django.utils import timezone
from rest_framework.request import Request

from base.accounts.permission_keys import VIEW_INVENTORY
from base.accounts.scoping import authority_of
from base.inheritance import compute, once
from base.view_engine import access
from base.view_engine.looks import look
from discovery import workspace
from fleet.operations import record_filters
from fleet.operations import services as operations
from fleet.operations.models import Operation
from fleet.operations.read_api import display_name
from fleet.operations.service_buttons import service_name
from monitoring import health, readings
from monitoring.models import AlertRule, Incident
from monitoring.models.incident import ACTIVE

NOT_MONITORED = "Not monitored"
MODEL = "monitoring.Incident"


def readable_active(request: Request) -> QuerySet[Incident]:
    """The open and acknowledged incidents that this person may read, by the record rule of
    `/incidents`."""
    ctx = authority_of(request, VIEW_INVENTORY, fresh_in_writes=True)
    rules = access.load()
    if rules.refusal(MODEL, "read", ctx) is not None:
        return Incident.objects.none()
    return rules.scoped(MODEL, ctx).filter(state__in=ACTIVE)


def active_incidents(request: Request, records: Sequence[Any]) -> dict[int, list[Incident]]:
    """`readable_active` of each environment. A server's incident has no environment, so it is in
    none."""

    def read() -> dict[int, list[Incident]]:
        found: dict[int, list[Incident]] = {record.pk: [] for record in records}
        rows = readable_active(request).filter(environment_id__in=found)
        rows = rows.order_by("worst", "-id")
        for incident in rows.select_related("rule"):
            found[incident.environment_id].append(incident)  # type: ignore[index]
        return found

    return once(request, ("active_incidents", *(r.pk for r in records)), read)


@dataclass(frozen=True)
class Problem:
    """The worst thing that is wrong with an environment."""

    tone: str
    icon: str
    text: str  # the line under the name
    short: str  # the mark, and Status in place of "Healthy"
    href: str | None = None
    incidents: int = 0  # the open ones; the worst of them is this problem


@dataclass(frozen=True)
class State:
    word: str  # Status
    look: dict[str, str] | None  # of a word that stands in place of Health's
    problem: Problem | None
    stop: uuid.UUID | None  # the operation that stopped it on purpose


def _as(look_of: tuple[str, str, str], text: str, short: str = "", **more: Any) -> Problem:
    """A problem in the tone and icon that `look_of` (model, field, value) has elsewhere."""
    found = look(*look_of)
    return Problem(found["tone"], found["icon"], text, short or text, **more)


def _incident(rows: list[Incident]) -> Problem | None:
    """The first of `active_incidents`, which are in the order of `Incident.worst`."""
    if not rows:
        return None
    worst = rows[0]
    return _as(
        (MODEL, "severity", worst.severity),
        worst.rule.label,
        "Open incident",
        href=f"/incidents/{worst.pk}",
        incidents=len(rows),
    )


def _monitored(
    one: health.Judged, servers: list[list[dict[str, Any]]], disk: AlertRule
) -> Problem | None:
    """What Health and the server's disk say, the server named neither here nor by a link."""
    if not one.slots:
        return None
    if one.status in (*health.FAILED, "agent_gone"):
        word = health.STATUS_WORDS[one.status]
        return _as(("tenancy.Environment", "health_status", word), word)
    used = max(
        (
            readings.value_of("host.disk_used_percent", {v["key"]: v["value"] for v in values}) or 0
            for values in servers
        ),
        default=0,
    )
    if not one.connection["agent"]["connected"] or used < disk.threshold:
        return None
    return _as(
        ("monitoring.AlertRule", "severity", disk.severity),
        f"Disk of its server: {used:.0f} % used",
        f"Server disk {used:.0f} % full",
    )


def _old_check(freshness: str) -> Problem | None:
    words = workspace.last_check(freshness)
    seen = look("discovery.Resource", "observation", freshness)
    return Problem(seen["tone"], seen["icon"], words, words) if words else None


def _state(one: health.Judged, problem: Problem | None) -> State:
    word = health.STATUS_WORDS[one.status] if one.slots or one.stop else NOT_MONITORED
    if problem is None or (one.slots and one.status in (*health.FAILED, "agent_gone")):
        return State(word, None, problem, one.stop)
    # never green or grey over a problem: its words stand there instead
    shown = {"label": problem.short, "tone": problem.tone, "icon": problem.icon}
    return State(problem.short, shown, problem, one.stop)


def _judged(request: Request, records: Sequence[Any]) -> dict[int, health.Judged]:
    key = ("environment_judged", *(r.pk for r in records))
    return once(request, key, lambda: health.judged(records, timezone.now()))


def states(request: Request, records: Sequence[Any]) -> dict[int, State]:
    """The one answer for the line, the mark, the order of the table and Status. Worst first: an
    incident the person may read, a failed status, the agent gone, the disk of the server at the
    limit, the last check out of date."""

    def read() -> dict[int, State]:
        now = timezone.now()
        incidents = active_incidents(request, records)
        found = _judged(request, records)
        values = health.server_values(found, now)
        seen = compute(records, request, "observation")["observation"]
        disk = AlertRule.objects.get(event_type="disk_usage_high")
        return {
            pk: _state(
                one,
                _incident(incidents[pk])
                or _monitored(one, values[pk], disk)
                or _old_check(seen[pk]["freshness"]),
            )
            for pk, one in found.items()
        }

    return once(request, ("environment_states", *(r.pk for r in records)), read)


RECENT = 20  # ended operations looked at for one that nothing mended
ENDED = (Operation.State.SUCCEEDED, Operation.State.FAILED, Operation.State.NEEDS_ATTENTION)
BAD_ENDS: dict[str, str] = {
    Operation.State.FAILED: "failed",
    Operation.State.NEEDS_ATTENTION: "needs attention",
}


def _line(kind: str, text: str, operation: Operation | None = None) -> dict[str, Any]:
    return {"kind": kind, "text": text, "at": None, "by": None, "href": None, "op": operation}


def _unmended(environment_id: int, services: Sequence[Any]) -> Operation | None:
    """The newest restart, start or stop that went wrong with no later success on each of its
    services: from the environment, or from the page of one service. A cancelled or rejected one
    changed nothing."""
    own = Q(target_rows__target_environment_id=environment_id)
    ended = Operation.objects.filter(
        own | record_filters.on_services(services),
        action_type__startswith="core.service.",
        state__in=ENDED,
    )
    ordered = ended.order_by(Coalesce("finished_at", "updated_at").desc())
    mended: set[tuple[int, str]] = set()
    for operation in ordered.select_related("principal")[:RECENT]:
        effects = operations.latest_effects(operation)
        on = {(effect["host_id"], service_name(effect)) for effect in effects}
        if operation.state == Operation.State.SUCCEEDED:
            mended |= on
        elif not on <= mended:
            return operation
    return None


def _resting(one: health.Judged, bad: Operation | None, named: set[int]) -> dict[str, Any]:
    """The state of an Odoo with no operation under way, the worst first."""
    if bad:
        verb = bad.action_type.rpartition(".")[2].capitalize()
        return _line("failed", f"{verb} {BAD_ENDS[bad.state]}", bad)
    if one.stop:
        return _line("stopped_on_purpose", health.STATUS_WORDS["stopped"])
    runs = {service: service.runs() for service in one.services}
    down = [service for service, running in runs.items() if running is False]
    # a check cannot say which of several services is down, the scan can
    unnamed = one.status == "service_stopped" and down and len(runs) > 1
    if not unnamed and (one.status == "agent_gone" or one.status in health.FAILED):
        return _line("problem", health.STATUS_WORDS[one.status])
    # with one service, a check that just answered is newer than the last scan
    if down and not (len(runs) == 1 and one.status == "healthy"):
        if len(down) == len(runs):
            return _line("stopped", health.STATUS_WORDS["service_stopped"])
        names = ", ".join(s.name for s in down if s.pk in named)
        text = f"{len(down)} of {len(runs)} services stopped"
        line = _line("stopped", f"{text}: {names}" if names else text)
        # the warning above would say it a second time, with less in it
        return {**line, "says": health.STATUS_WORDS["service_stopped"]}
    if all(runs.values()) or one.status in ("healthy", "business_failed"):
        return _line("running", "Running")
    return _line("unchecked", "Not checked yet")


def odoo_states(request: Request, records: Sequence[Any]) -> dict[int, dict[str, Any] | None]:
    """The line under the name of each environment that has an Odoo. Who did it, and the way to the
    operation, only for who may read that operation."""
    judged = _judged(request, records)
    ctx = authority_of(request, VIEW_INVENTORY, fresh_in_writes=True)
    rules = access.load()
    services = [service.pk for one in judged.values() for service in one.services]
    named = set(
        rules.scoped("discovery.Resource", ctx).filter(pk__in=services).values_list("pk", flat=True)
    )
    result: dict[int, dict[str, Any] | None] = {}
    for pk, one in judged.items():
        if not one.services:
            result[pk] = None
            continue
        line = _resting(one, _unmended(pk, one.services), named)
        if line["kind"] == "stopped_on_purpose":
            line["op"] = (
                Operation.objects.select_related("principal").filter(pk__in=[one.stop]).first()
            )
        if operation := line.pop("op"):
            line["at"] = (operation.finished_at or operation.created_at).isoformat()
            readable = rules.scoped("operations.Operation", ctx).filter(pk=operation.pk)
            if readable.exists():
                line["href"] = f"/operations/{operation.pk}"
                line["by"] = display_name(operation.principal)
        result[pk] = line
    return result


def summary(found: Sequence[State]) -> tuple[str, dict[str, str] | None]:
    """Of several environments: how many have a problem, in the colour of the worst. Without one,
    "All healthy" only when each is known to be."""
    if not found:
        return "", None
    problems = [s.problem for s in found if s.problem]
    if problems:
        worst = min(problems, key=lambda p: workspace.mark(p.short, p.tone)["rank"])
        return _said(f"{len(problems)} with a problem", worst.tone, worst.icon)
    unsure = [s.word for s in found if s.word != health.STATUS_WORDS["healthy"]]
    if not unsure:
        return _said("All healthy", "success", "check")
    words = set(unsure)
    word = unsure[0].lower() if len(words) == 1 else "not monitored or not known"
    return _said(f"{len(unsure)} {word}", "neutral", "unknown")


def _said(label: str, tone: str, icon: str) -> tuple[str, dict[str, str]]:
    return label, {"label": label, "tone": tone, "icon": icon}
