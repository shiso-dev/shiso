"""Store one scan's observations: new candidates, refreshed candidates, drift for adopted ones.

An adopted resource is never overwritten (decision 0040): a changed attribute becomes a
`DriftProposal` and the resource keeps what the operator accepted; only `status`, `last_seen`,
`last_scan` and `evidence` follow the scan. A candidate simply takes the new values.

An adopted runtime that does not run tells a scan almost nothing (no process, so no configuration
and no database). Only its status follows the scan; its links stay as last seen, so it can still be
started, and its attributes are compared again when it next runs. Only a container that stands
somewhere else than the adopted one is told apart also when it does not run.
"""

import re
from datetime import datetime
from typing import Any

from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from base.tracking import track
from discovery import visitors
from discovery.derive import K, derive
from discovery.models import DriftProposal, PlaceName, Relation, Resource, Scan
from discovery.models.resource import UNCONFIRMED
from discovery.observation import clock_ahead, last_good_scan, saw_everything
from discovery.observe import PROXIES, Key, Obs, Observed, observe
from discovery.own_changes import learn_numbers, others_changes
from fleet.agents.models import AgentTaskResult

R = Resource.State
UNSTORABLE = re.compile("[\x00\ud800-\udfff]")  # PostgreSQL takes no text with one of these
PLACE = ("config", "config_path", "folder")  # where the service of these names was found
STATE_KEYS = ("state", "active_state", "sub_state", "main_pid")
PRIMARY_PROBES = {  # the probe whose silence means "not there", by resource flavor
    "systemd": "systemd.units",
    "compose": "compose.docker",
    "nginx": "edge.nginx",
    "caddy": "edge.caddy",
    "traefik": "edge.traefik",
}


def _stopped(status: dict[str, Any]) -> bool:
    """The unit has no main process (stopped, failed, or waiting to be restarted), or the container
    was created or has exited."""
    if "active_state" in status:
        return status["active_state"] != "active" and not status.get("main_pid")
    return status.get("state") in ("created", "exited", "dead")


def clean(value: Any) -> Any:
    """What an agent sent, as PostgreSQL can store it: a client writes some of these texts. The
    replaced character stays visible, so that no name becomes another one's."""
    if isinstance(value, str):
        return UNSTORABLE.sub("\ufffd", value)
    if isinstance(value, dict):
        return {clean(k): clean(v) for k, v in value.items()}
    return [clean(v) for v in value] if isinstance(value, list) else value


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


def _controlled_since(scan: Scan) -> set[str]:
    """The services a person stopped, started or restarted after this scan began: it may have read
    their state before that, and what the agent read last is newer."""
    ended = AgentTaskResult.objects.filter(
        task__agent__host_id=scan.host_id,
        task__type__startswith="core.service.",
        state__in=["succeeded", "failed"],
        received_at__gt=scan.started_at,
    )
    return set(ended.values_list("task__resource", flat=True))


def _status(obs: Obs, existing: Resource, controlled: set[str]) -> dict[str, Any]:
    name = obs.attributes.get("unit") or obs.status.get("container")
    if f"service:{existing.host_id}.{name}" not in controlled:
        return obs.status
    kept = {k: v for k, v in existing.status.items() if k in STATE_KEYS}
    return {k: v for k, v in obs.status.items() if k not in STATE_KEYS} | kept


def _moved(obs: Obs, existing: Resource) -> dict[str, Any]:
    """Where this scan found the service, if it was adopted from another place: it may be another
    service with the same names. A stopped unit says nothing: what was seen last holds."""
    seen = {k: obs.attributes[k] for k in PLACE if obs.attributes.get(k)}
    if not seen:
        return dict(existing.status.get("moved", {}))
    return {k: v for k, v in seen.items() if existing.attributes.get(k) not in (None, v)}


def _may_be_another(obs: Obs, existing: Resource) -> bool:
    """Nobody has adopted the service, and it was gone, away (a rejected one) or released since the
    scan before or changed its place (for an adopted one, `_moved` waits until that is accepted)."""
    if existing.state == R.ADOPTED:
        return False
    if existing.state == R.GONE or existing.status.get("away") or existing.status.get("released"):
        return True
    return any(existing.attributes.get(k) != obs.attributes.get(k) for k in PLACE)


def _changed_hands(old: dict[str, Any], obs: Obs) -> bool:
    """Whether a site is known now, and had visitors of somebody else, or of nobody knows whom."""
    before, now = old.get("behind"), obs.status.get("behind")
    return now is not None and (before is None or not set(before) <= set(now))


def _keep_known_since(scan: Scan, probes: dict[str, Any], changed: set[str], now: Any) -> None:
    """Each proxy whose sites this scan knows, all of them, gets the time since when that is so:
    lines before it may be anybody's. It goes on from scan to scan, and begins now after a scan
    that failed or missed something, a gap, or a site that changed hands: what was there before may
    have stayed until a moment ago. By the server's clock, as the lines are; a time that is still to
    come there was written while that clock was wrong."""
    if not saw_everything(scan.host_id, probes):
        return
    last = last_good_scan(scan.host_id)
    begins = (now + clock_ahead(scan.host_id)).isoformat()
    for name, probe in probes.items():
        if probe.get("unread") != []:
            continue
        known = last.probes.get(name, {}).get("known_since") if last else None
        keep = known and name.removeprefix("edge.") not in changed
        since = min(known, begins, key=datetime.fromisoformat) if keep else begins
        probes[name] = {**probe, "known_since": since}


def _set_state(resource: Resource, state: Any) -> None:
    """Of one nobody adopted, that comes and goes: its history does not tell, or a container that
    runs for a minute every quarter of an hour would fill it for ever."""
    resource.state = state
    Resource.objects.filter(pk=resource.pk).update(state=state)


def _upsert(
    scan: Scan, obs: Obs, existing: Resource | None, now: Any, controlled: set[str]
) -> Resource:
    stamp = now.isoformat()
    if existing is None:
        found = Resource.objects.create(
            kind=obs.kind, flavor=obs.flavor, identity=obs.identity, name=obs.name,
            host=scan.host, attributes=obs.attributes, status=obs.status,
            evidence=_evidence({}, obs, scan, stamp), first_seen=now, last_seen=now,
            first_scan=scan, last_scan=scan,
        )  # fmt: skip
        track(found, None)
        return found
    moved: dict[str, Any] = {}
    if _may_be_another(obs, existing):
        existing.doubt_databases()
    if existing.state == R.ADOPTED:
        moved = _moved(obs, existing)
        if not moved and not existing.attributes.get("folder") and obs.attributes.get("folder"):
            existing.attributes["folder"] = obs.attributes["folder"]  # learned, not a change
        if not moved:
            learn_numbers(existing, obs.attributes, scan)
        changes = others_changes(
            changes_between(existing.attributes, obs.attributes), existing, scan
        )
        if obs.kind == Resource.Kind.RUNTIME and _stopped(obs.status):
            changes = {k: c for k, c in changes.items() if k in moved and c["to"]}
        _propose(existing, scan, changes)
    else:
        existing.attributes, existing.name = obs.attributes, obs.name
        if existing.state == R.GONE:
            _set_state(existing, R.CANDIDATE)
    kept: dict[str, Any] = {}
    if existing.host_id != scan.host_id:  # only its own server says whether it is used there
        kept = {k: v for k, v in existing.status.items() if k in ("unused", "visitors")}
    status = _status(obs, existing, controlled) | kept
    existing.status = status | ({"moved": moved} if moved else {})
    existing.evidence = _evidence(existing.evidence, obs, scan, stamp)
    existing.last_seen, existing.last_scan = now, scan
    existing.save()
    track(existing, None)
    return existing


def _absent_sites(
    scan: Scan, probes: dict[str, Any], were: dict[int, visitors.Who], changed: set[str], now: Any
) -> None:
    """The sites a scan did not find any more, rejected ones too: they still have visitors, those
    who `were` theirs. `absent` becomes the time of the first scan that read all of the proxy
    without finding the site: until then it may only be in a part that was not read. The proxy of a
    site first missed now is `changed`."""
    whole_list = probes.get("edge.routes", {}).get("status", "ok") == "ok"  # else it was cut
    routes = visitors.sites(scan.host_id).exclude(last_scan=scan)
    for route in routes.filter(~Q(status__has_key="absent") | Q(status__absent=True)):
        probe = probes.get(PRIMARY_PROBES.get(route.flavor, ""), {})
        absent = route.status.get("absent")
        if probe.get("status") != "ok" or isinstance(absent, str):
            continue
        if not absent:
            changed.add(route.flavor)
            who = visitors.of_removed(route, were[route.pk], scan)
            route.status = {"absent": True, "visitors": who}
        if probe.get("unread") == [] and whole_list:
            route.status["absent"] = now.isoformat()
        route.save(update_fields=["status"])


def _former_links(scan: Scan) -> None:
    """Where a site led to before a scan that found it somewhere else: the link stays as history.
    Those of a site that is gone keep what its last scan knew."""
    links = Relation.objects.filter(kind=K.ROUTES_TO, source__host=scan.host)
    links.exclude(last_scan=F("source__last_scan")).update(basis="earlier")


def _vanished(scan: Scan, seen: set[Key], probes: dict[str, Any]) -> int:
    """What a scan did not find any more."""
    count = 0
    stale = Resource.objects.filter(
        host=scan.host,
        kind__in=[Resource.Kind.RUNTIME, Resource.Kind.ROUTE],  # seen directly
    ).exclude(Q(state=R.GONE) | Q(state=R.REJECTED, kind=Resource.Kind.ROUTE))
    for r in stale.exclude(last_scan=scan):
        if (r.kind, r.identity) in seen:
            continue
        probe = probes.get(PRIMARY_PROBES.get(r.flavor, ""), {})
        if probe.get("status") != "ok":
            continue  # a probe that failed says nothing about what is absent
        if r.state == R.REJECTED:  # it stays rejected
            r.status = {**r.status, "away": True}  # until a scan finds it again
            r.save(update_fields=["status"])
            continue
        if r.state == R.ADOPTED and r.flavor == "systemd" and _stopped(r.status):
            # listed by its process, so a stopped unit is not listed: not gone, but it may be
            r.status = {**r.status, "unlisted": True}  # until a scan finds it again
            r.save(update_fields=["status"])
            continue
        if r.state == R.ADOPTED:
            r.status = {**r.status, "missing": True}  # until a scan finds it again
            r.save(update_fields=["status"])
            _propose(r, scan, {"present": {"from": True, "to": False}})
        else:
            _set_state(r, R.GONE)
        count += 1
    return count


def record_service_state(host_id: int, args: dict[str, Any], output: dict[str, Any]) -> None:
    """The state the agent read last, right after it controlled the service `args` name: the page is
    right at once, and a scan knows that a unit it can no longer list was stopped. Without one (the
    agent died, or could not read it) the state is unknown until the next scan, not the old one."""
    after = output.get("after")
    after = after if isinstance(after, dict) else {}
    state = after.get("state")
    active, _, sub = (state if state and isinstance(state, str) else "unknown").partition("/")
    runtimes = (
        Resource.objects.select_for_update()
        .filter(host_id=host_id, kind=Resource.Kind.RUNTIME)
        .order_by("pk")
    )
    if "container" in args:
        for runtime in runtimes.filter(flavor="compose", status__container=args["container"]):
            runtime.status = {**runtime.status, "state": active}
            runtime.save(update_fields=["status"])
        return
    for runtime in runtimes.filter(flavor="systemd", attributes__unit=args["unit"]):
        runtime.status = {**runtime.status, "active_state": active, "sub_state": sub}
        runtime.status.pop(
            "main_pid", None
        )  # of the process before; the next scan reads the new one
        if after.get("active") is False:
            runtime.status["main_pid"] = 0
        runtime.save(update_fields=["status"])


def _carry(scan: Scan, runtime: Resource, previous: int) -> None:
    """Bring the links of a stopped runtime, and of the databases it serves, from the scan that last
    knew them to this one, together with what they point at (`derive` reads by `last_scan`)."""
    known = Relation.objects.filter(last_scan_id=previous)
    databases = known.filter(source=runtime, kind=K.SERVES).values_list("target", flat=True)
    links = list(known.filter(source__in=[runtime.pk, *databases]))
    Relation.objects.filter(pk__in=[x.pk for x in links]).update(last_scan=scan)
    Resource.objects.filter(pk__in=[x.target_id for x in links], last_scan_id=previous).update(
        last_scan=scan
    )


def _relate(scan: Scan, rows: dict[Key, Resource], observed: Observed) -> None:
    """A database that a service has left can come back with another client's data: its link waits
    until an administrator assigns it again."""
    serving = set()
    for (kind, src, tgt), basis in observed.relations.items():
        seen: dict[str, Any] = {"basis": basis, "last_scan": scan}
        found = seen
        if kind == K.SERVES:  # who confirmed the link counts, not how this scan saw it
            seen = {"last_scan": scan}
            serving.add(rows[src].pk)
            if rows[tgt].environment_id is not None:
                found = {"basis": UNCONFIRMED, "last_scan": scan}
        Relation.objects.update_or_create(
            kind=kind, source=rows[src], target=rows[tgt], defaults=seen, create_defaults=found
        )
    left = Relation.objects.filter(kind=K.SERVES, source__in=serving).exclude(last_scan=scan)
    left.update(basis=UNCONFIRMED)


def _name_places(rows: dict[Key, Resource], observed: Observed) -> None:
    """In one order for every scan: two of them that write the same new names wait, never both."""
    named = [
        (o.place_name, rows[k])
        for k, o in observed.resources.items()
        if o.kind == Resource.Kind.DATABASE
    ]
    for text, row in sorted(named, key=lambda n: n[0]):
        row.place_name = PlaceName.objects.get_or_create(text=text)[0] if text else None
        row.save(update_fields=["place_name"])


def _locked(scan: Scan, observed: Observed) -> dict[Key, Resource]:
    """The known rows of what this scan found. They and every other row it may write are locked, by
    pk as `adoption.lock_rows` does, so that nothing a person changes meanwhile is written back."""
    linked = Relation.objects.filter(source__host=scan.host).values("target")
    rows = Resource.objects.select_for_update().filter(
        Q(identity__in=[i for _, i in observed.resources]) | Q(host=scan.host) | Q(pk__in=linked)
    )
    found = {(r.kind, r.identity): r for r in rows.order_by("pk")}
    _rename(found, observed, scan.host_id)
    return {key: r for key, r in found.items() if key in observed.resources}


def _rename(found: dict[Key, Resource], observed: Observed, host: int) -> None:
    """A PostgreSQL server or database that this scan calls by a better identity stays the same
    record, with its environment and the doubts about it. Only when this very service, as it is
    now, had the former one, and no other service ever did: else it is offered again. A database
    offered again gets one `PlaceName` with the former record, as it may be that one: also when the
    service of this server that had it is not there any more, perhaps under another name."""
    link_of = {Resource.Kind.DATABASE: K.SERVES, Resource.Kind.POSTGRES_SERVER: K.USES_SERVER}
    for key, obs in observed.resources.items():
        former = next((f for i in obs.formerly if (f := found.get((obs.kind, i)))), None)
        if former is None or (obs.kind, former.identity) in observed.resources:
            continue
        link = link_of[Resource.Kind(obs.kind)]
        users = Resource.objects.filter(relations_out__kind=link, relations_out__target=former)
        ever = {(r.kind, r.identity) for r in users}
        now = {s for kind, s, target in observed.relations if kind == link and target == key}
        if key not in found and len(ever) == 1 and ever == now:
            del found[(obs.kind, former.identity)]
            former.identity, former.name = obs.identity, obs.name
            former.attributes = obs.attributes
            found[key] = former
        elif obs.kind == Resource.Kind.DATABASE:
            seen = [i for _, i in observed.resources]
            gone = users.filter(host_id=host).exclude(identity__in=seen)
            if now & (ever | _had(former)) or gone.exists():
                _share_name(obs, former)


def _share_name(obs: Obs, former: Resource) -> None:
    """A record holds one name. One that the scan worked out stays, and the former record gets it if
    it has none; else the database of this scan takes the former record's."""
    # empty, or a name of this server's own: it says nothing about other servers
    own = not obs.place_name or re.match(r"h\d+/", obs.place_name)
    if former.place_name is None:
        text = former.identity.removeprefix("pg@") if own else obs.place_name
        former.place_name, _ = PlaceName.objects.get_or_create(text=text)
        former.save(update_fields=["place_name"])
    if own:
        obs.place_name = former.place_name.text


def _had(database: Resource) -> set[Key]:
    """The services that have left a database."""
    links = Resource.objects.filter(relations_out__kind=K.SERVED, relations_out__target=database)
    return {(r.kind, r.identity) for r in links}


def store(scan: Scan, observed: Observed) -> dict[str, int]:
    now = timezone.now()
    existing = _locked(scan, observed)
    were, unused = visitors.before(scan.host_id), visitors.unused_before(scan.host_id)
    changed = set()  # the proxies whose log had visitors of somebody else until now
    for key, obs in observed.resources.items():
        if obs.kind != Resource.Kind.ROUTE or key not in existing:
            continue
        if existing[key].status.get("absent"):  # and any proxy may have had them meanwhile
            changed |= set(PROXIES)
        elif "visitors" not in existing[key].status or _changed_hands(existing[key].status, obs):
            changed.add(obs.flavor)
    stopped = {
        key: r.last_scan_id
        for key, r in existing.items()
        if r.kind == Resource.Kind.RUNTIME
        and r.state == R.ADOPTED
        and _stopped(observed.resources[key].status)
    }
    controlled = _controlled_since(scan)
    rows = {
        k: _upsert(scan, o, existing.get(k), now, controlled) for k, o in observed.resources.items()
    }
    _name_places(rows, observed)
    _relate(scan, rows, observed)
    for key, previous in stopped.items():
        _carry(scan, rows[key], previous)
    _former_links(scan)
    _absent_sites(scan, observed.probes, were, changed, now)
    gone = _vanished(scan, set(rows), observed.probes)
    changed |= visitors.write_down(scan, were)
    complete = saw_everything(scan.host_id, observed.probes)
    if visitors.write_down_unused(scan, unused, now.isoformat() if complete else None):
        changed |= set(PROXIES)
    _keep_known_since(scan, observed.probes, changed, now)
    derive(scan, rows.values())
    counts: dict[str, int] = {}
    for o in observed.resources.values():
        counts[o.kind] = counts.get(o.kind, 0) + 1
    return {**counts, "gone": gone}


@transaction.atomic
def ingest(scan: Scan, outputs: dict[str, dict[str, Any]]) -> Scan:
    observed = observe(scan.host_id, clean(outputs))
    scan.probes, scan.jobs = observed.probes, observed.jobs  # before `derive` reads them
    scan.summary = store(scan, observed)
    scan.state, scan.finished_at = Scan.State.SUCCEEDED, timezone.now()
    scan.save()
    return scan
