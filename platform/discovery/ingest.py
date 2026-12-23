"""Store one scan's observations: new candidates, refreshed candidates, drift for adopted ones.

An adopted resource is never overwritten (decision 0040): a changed attribute becomes a
`DriftProposal` and the resource keeps what the operator accepted; only `status`, `last_seen`,
`last_scan` and `evidence` follow the scan. A candidate simply takes the new values.
"""

from datetime import timedelta
from typing import Any

from django.db import transaction
from django.utils import timezone

from discovery.derive import derive
from discovery.models import DriftProposal, Relation, Resource, Scan
from discovery.observation import last_good_scan, saw_everything
from discovery.observe import Key, Obs, Observed, observe

R = Resource.State
PRIMARY_PROBES = {  # the probe whose silence means "not there", by resource flavor
    "systemd": "systemd.units",
    "compose": "compose.docker",
    "nginx": "edge.nginx",
    "caddy": "edge.caddy",
    "traefik": "edge.traefik",
}


def changes_between(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    return {
        k: {"from": old.get(k), "to": new.get(k)}
        for k in sorted(old.keys() | new.keys())
        if old.get(k) != new.get(k)
    }


def _propose(resource: Resource, scan: Scan, changes: dict[str, Any]) -> None:
    # an open proposal is not repeated, and neither is one an operator already rejected
    known = resource.proposals.filter(
        state__in=[DriftProposal.State.OPEN, DriftProposal.State.REJECTED]
    )
    if changes and not any(p.changes == changes for p in known):
        DriftProposal.objects.create(resource=resource, scan=scan, changes=changes)


def _evidence(old: dict[str, Any], obs: Obs, scan: Scan, now: str) -> dict[str, Any]:
    return {**old, **{s: {"scan": scan.pk, "at": now} for s in obs.sources}}


def _changed_hands(old: dict[str, Any], obs: Obs) -> bool:
    """Whether a site is known now, and had visitors of somebody else, or of nobody knows whom."""
    before, now = old.get("behind"), obs.status.get("behind")
    return now is not None and (before is None or not set(before) <= set(now))


def _keep_known_since(scan: Scan, probes: dict[str, Any], changed: set[str], now: Any) -> None:
    """Each proxy whose sites this scan knows, all of them, gets the time since when that is so:
    lines before it may be anybody's. It goes on from scan to scan, and begins now after a scan
    that failed or missed something, a gap, or a site that changed hands: what was there before may
    have stayed until a moment ago. By the server's clock, as the lines are."""
    if not saw_everything(scan.host_id, probes):
        return
    last = last_good_scan(scan.host_id)
    ahead = max([-a.clock_skew_ms for a in scan.host.agents.filter(revoked_at=None)] + [0])
    begins = (now + timedelta(milliseconds=ahead)).isoformat()
    for name, probe in probes.items():
        if probe.get("unread") != []:
            continue
        known = last.probes.get(name, {}).get("known_since") if last else None
        keep = known and name.removeprefix("edge.") not in changed
        probes[name] = {**probe, "known_since": known if keep else begins}


def _upsert(scan: Scan, obs: Obs, existing: Resource | None, now: Any) -> Resource:
    stamp = now.isoformat()
    if existing is None:
        return Resource.objects.create(
            kind=obs.kind, flavor=obs.flavor, identity=obs.identity, name=obs.name,
            host=scan.host, attributes=obs.attributes, status=obs.status,
            evidence=_evidence({}, obs, scan, stamp), first_seen=now, last_seen=now,
            first_scan=scan, last_scan=scan,
        )  # fmt: skip
    if existing.state == R.ADOPTED:
        _propose(existing, scan, changes_between(existing.attributes, obs.attributes))
    else:
        existing.attributes, existing.name = obs.attributes, obs.name
        existing.state = R.CANDIDATE if existing.state == R.GONE else existing.state
    existing.status = obs.status
    existing.evidence = _evidence(existing.evidence, obs, scan, stamp)
    existing.last_seen, existing.last_scan = now, scan
    existing.save()
    return existing


def _vanished(scan: Scan, seen: set[Key], probes: dict[str, Any], changed: set[str]) -> int:
    """What a scan did not find any more. The proxy of a site first missed now is `changed`."""
    count = 0
    stale = Resource.objects.filter(
        host=scan.host,
        kind__in=[Resource.Kind.RUNTIME, Resource.Kind.ROUTE],  # seen directly
    ).exclude(state__in=[R.GONE, R.REJECTED])
    for r in stale.exclude(last_scan=scan):
        if (r.kind, r.identity) in seen:
            continue
        probe = probes.get(PRIMARY_PROBES.get(r.flavor, ""), {})
        if probe.get("status") != "ok":
            continue  # a probe that failed says nothing about what is absent
        if r.kind == Resource.Kind.ROUTE and not r.status.get("absent"):
            r.status = {"absent": True, "behind": None}
            changed.add(r.flavor)
            r.save(update_fields=["status"])
        if r.state == R.ADOPTED:
            _propose(r, scan, {"present": {"from": True, "to": False}})
        else:
            r.state = R.GONE
            r.save(update_fields=["state"])
        count += 1
    return count


def store(scan: Scan, observed: Observed) -> dict[str, int]:
    now = timezone.now()
    keys = list(observed.resources)
    existing = {
        (r.kind, r.identity): r for r in Resource.objects.filter(identity__in=[i for _, i in keys])
    }
    changed = {
        obs.flavor
        for key, obs in observed.resources.items()
        if obs.kind == Resource.Kind.ROUTE and key in existing
        and _changed_hands(existing[key].status, obs)
    }  # fmt: skip
    rows = {k: _upsert(scan, o, existing.get(k), now) for k, o in observed.resources.items()}
    for (kind, src, tgt), basis in observed.relations.items():
        Relation.objects.update_or_create(
            kind=kind, source=rows[src], target=rows[tgt],
            defaults={"basis": basis, "last_scan": scan},
        )  # fmt: skip
    gone = _vanished(scan, set(rows), observed.probes, changed)
    _keep_known_since(scan, observed.probes, changed, now)
    derive(scan, rows.values())
    counts: dict[str, int] = {}
    for o in observed.resources.values():
        counts[o.kind] = counts.get(o.kind, 0) + 1
    return {**counts, "gone": gone}


@transaction.atomic
def ingest(scan: Scan, outputs: dict[str, dict[str, Any]]) -> Scan:
    observed = observe(scan.host_id, outputs)
    scan.summary = store(scan, observed)
    scan.probes, scan.jobs = observed.probes, observed.jobs
    scan.state, scan.finished_at = Scan.State.SUCCEEDED, timezone.now()
    scan.save()
    return scan
