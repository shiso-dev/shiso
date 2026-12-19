"""Scope-safe age and completeness. All inventory freshness decisions live here."""

from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
from typing import Any

from django.db.models import Prefetch, Q, QuerySet
from django.utils import timezone

from base.configuration.values import settings_value
from discovery.models import Relation, Resource
from fleet.agents.models import Agent, Host
from fleet.agents.services import is_live


def rescan_interval() -> timedelta:
    return timedelta(minutes=int(settings_value("discovery.rescan_interval_minutes")))


def rescan_stale_after() -> timedelta:
    return 3 * rescan_interval()  # three missed re-scans (0045)


FRESHNESS = ("fresh", "stale", "offline", "unknown")  # increasing severity


def sample_stale_after() -> timedelta:
    return 3 * timedelta(
        seconds=int(settings_value("fleet.sample_interval_seconds"))
    )  # three missed samples


def freshness(resource: Resource, now: datetime, sample_at: datetime | None = None) -> str:
    """`sample_at` is the platform time of the newest sample of the resource's server (Q6, supplied
    by `monitoring`); a resource is stale after three missed sample intervals. With no sample the
    scan rule below stays."""
    if resource.state == Resource.State.GONE or resource.last_seen is None:
        return "unknown"
    online = resource.host.state != Host.State.REVOKED and any(
        agent.revoked_at is None and is_live(agent.last_seen, now)
        for agent in resource.host.agents.all()
    )
    if not online:
        return "offline"
    if sample_at is not None:
        return "stale" if now - sample_at > sample_stale_after() else "fresh"
    if now - resource.last_seen > rescan_stale_after():
        return "stale"
    return "fresh"


def with_observation(qs: QuerySet[Resource]) -> QuerySet[Resource]:
    return qs.select_related("host", "last_scan").prefetch_related(
        Prefetch("host__agents", queryset=Agent.objects.filter(revoked_at__isnull=True))
    )


def sampled_for(resources: Iterable[Resource]) -> dict[int, datetime]:
    """Server id to the platform time of its newest sample, for a batch of resources. Core has
    none: `monitoring` annotates the agents (`Agent.with_last_sample`, decision 0163)."""
    newest: dict[int, datetime] = {}
    for resource in resources:
        times = [
            at
            for agent in resource.host.agents.all()
            if (at := getattr(agent, "last_sample", None))
        ]
        if times:
            newest[resource.host_id] = max(times)
    return newest


def observation(
    resources: Iterable[Resource],
    now: datetime | None = None,
    sampled: Mapping[int, datetime] | None = None,
) -> dict[str, Any]:
    """`sampled`: server id to the platform time of its newest sample, when a module supplies it."""
    rows = list(resources)
    now = now or timezone.now()
    sampled = sampled or {}
    states = [freshness(resource, now, sampled.get(resource.host_id)) for resource in rows]
    times = [resource.last_seen for resource in rows if resource.last_seen is not None]
    return {
        "observed_at": min(times) if times else None,
        "freshness": max(states, key=FRESHNESS.index) if states else "unknown",
        "complete": bool(rows)
        and all(
            resource.last_scan.state == "succeeded" and not resource.last_scan.partial
            for resource in rows
        ),
    }


def environment_resources(ids: list[int]) -> dict[int, list[Resource]]:
    """Adopted databases and their adopted runtime/filestore, with a fixed query count."""
    links = list(
        Relation.objects.filter(
            Q(kind="serves", target__environment_id__in=ids)
            | Q(kind="stored_in", source__environment_id__in=ids)
        ).values_list(
            "kind", "source_id", "target_id", "source__environment_id", "target__environment_id"
        )
    )
    related = {pk for _, source, target, _, _ in links for pk in (source, target)}
    resources = Resource.objects.filter(
        Q(environment_id__in=ids) | Q(pk__in=related), state=Resource.State.ADOPTED
    ).select_related("host", "last_scan")
    by_id = {resource.pk: resource for resource in resources}
    agents: dict[int, list[Agent]] = {}
    for agent in Agent.with_last_sample(
        Agent.objects.filter(
            host_id__in=[resource.host_id for resource in by_id.values()] or [-1],
            revoked_at__isnull=True,
        )
    ):
        agents.setdefault(agent.host_id, []).append(agent)
    for resource in by_id.values():
        resource.host._prefetched_objects_cache = {  # type: ignore[attr-defined]
            "agents": agents.get(resource.host_id, [])
        }
    grouped: dict[int, dict[int, Resource]] = {pk: {} for pk in ids}
    for resource in by_id.values():
        if resource.environment_id in grouped:
            grouped[resource.environment_id][resource.pk] = resource
    for kind, source, target, source_env, target_env in links:
        env, pk = (target_env, source) if kind == "serves" else (source_env, target)
        if env in grouped and pk in by_id:
            grouped[env][pk] = by_id[pk]
    return {pk: list(rows.values()) for pk, rows in grouped.items()}
