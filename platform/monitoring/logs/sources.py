"""Which logs a subject has, from what discovery adopted. A source is a key the screen shows and the
{kind, ref} the agent reads; nothing here comes from the browser except the key."""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from django.apps import apps

from discovery.observation import last_good_scan

AGENT_UNIT = "shiso-agent.service"  # amendment 0177: the agent's own log is a source of a server
POSTGRES = "/var/log/postgresql/*.log"  # the newest match is read
# how discovery knows that all of a site leads to one Odoo of this server
ROUTE_BASES = ("proxy_port", "traefik_labels", "redirect")
# Nginx writes its error log in the server's own time without a zone, which is read as UTC: a line
# may look up to 14 hours later than it is
NO_ZONE_MS = {"proxy_error": 24 * 3600 * 1000}
PROXY_FILES = {
    "nginx": [("proxy_error", "Web proxy errors", "/var/log/nginx/error.log"),
              ("proxy_access", "Web proxy access", "/var/log/nginx/access.log")],
    "caddy": [("proxy", "Web proxy", "/var/log/caddy/*.log")],
    "traefik": [("proxy", "Web proxy", "/var/log/traefik/*.log")],
}  # fmt: skip


@dataclass(frozen=True)
class Source:
    key: str
    label: str
    kind: str  # container | journal | file
    ref: str
    setup: str  # what the operator enables on the host when the helper refuses it
    # Unix ms: the person reads no line before it, and none without a certain time. 0: every line.
    since: int = field(default=0, compare=False)

    def shown(self) -> dict[str, str]:
        return {"key": self.key, "label": self.label}


def _resources(host_id: int, kind: str, environment_id: int | None) -> Any:
    rows = apps.get_model("discovery", "Resource").objects.filter(
        host_id=host_id, kind=kind, state="adopted"
    )
    return (
        rows.filter(environment_id=environment_id) if environment_id and kind != "runtime" else rows
    )


def _setup(name: str, key: str) -> str:
    return (
        f'Add "{name}" to {key} in /etc/shiso-agent/helper.toml, then restart shiso-agent-helper.'
    )


def _odoo(attributes: dict[str, Any], status: dict[str, Any]) -> Source | None:
    """The log of one Odoo runtime: the journal of its unit, or its container by the name the last
    scan saw (the helper looks up the ID)."""
    if unit := attributes.get("unit"):
        setup = _setup(unit, "allow_log_units")
        return Source(f"odoo:{unit}", f"Odoo ({unit})", "journal", unit, setup)
    if name := status.get("container"):
        setup = _setup(name, "allow_log_containers")
        return Source(f"container:{name}", f"Odoo ({name})", "container", name, setup)
    return None


def _several(status: dict[str, Any]) -> bool:
    """Several containers share this record and only the first one's name: its log is not the
    service's, so it is offered to nobody. The record still counts as an owner of the name."""
    return bool(status.get("containers", 1) != 1)


def _assemble(
    odoo: list[Source],
    flavors: set[str],
    *,
    with_agent: bool,
    with_postgres: bool = True,
    since: dict[str, int] | None = None,
) -> list[Source]:
    """`since`: the proxies' `proxy_since`, for a person who does not read every line."""
    out = list(odoo)
    if with_postgres:
        pg = f"Add {POSTGRES} to allow_log_paths in /etc/shiso-agent/helper.toml."
        out.append(Source("postgres", "PostgreSQL", "file", POSTGRES, pg))
    for flavor in sorted(flavors & set(PROXY_FILES)):
        for key, label, ref in PROXY_FILES[flavor]:
            setup = f"Add {ref} to allow_log_paths in /etc/shiso-agent/helper.toml."
            begins = since[flavor] + NO_ZONE_MS.get(key, 0) if since else 0
            out.append(Source(key, label, "file", ref, setup, begins))
    if with_agent:
        setup = _setup(AGENT_UNIT, "allow_log_units")
        out.append(Source("agent", "SHISO agent", "journal", AGENT_UNIT, setup))
    return out


def _present(host_id: int, kind: str) -> Any:
    """What the scans found on this server and did not find gone, adopted or not."""
    rows = apps.get_model("discovery", "Resource").objects.filter(host_id=host_id, kind=kind)
    return rows.exclude(state="gone")


def postgresql_users(host_id: int) -> set[int | None]:
    """The environments that use this server's PostgreSQL. Always unknown for now, which leaves its
    log to administrators: Odoo on another machine may use it, and no scan here shows that."""
    return {None}


def proxy_users(host_id: int) -> set[int | None]:
    """The environments whose visitors may be in this server's web proxy log since `proxy_since`:
    those of every site and of every database and Odoo service on the server. None stands for
    anybody's, which leaves the log to administrators: a database nobody assigned, an Odoo service
    whose databases are unknown, a site that does not lead to an Odoo here, or no last scan that
    read everything."""
    known = set(_present(host_id, "database").values_list("environment_id", flat=True))
    for runtime in _present(host_id, "runtime"):
        known |= runtime.certain_environments()
    routes = apps.get_model("discovery", "Resource").objects.filter(host_id=host_id, kind="route")
    flavors = set()
    for route in routes.exclude(state="gone").prefetch_related("relations_out__target"):
        flavors.add(route.flavor)
        known |= _visitors_of(route)
    if last_good_scan(host_id) is None or not flavors <= proxy_since(host_id).keys():
        known.add(None)
    return known


def agent_too_old(host_id: int) -> bool:
    """Whether an update of the agent is what the log of this server's web proxy waits for."""
    scan = last_good_scan(host_id)
    old = bool(scan and scan.probes.get("agent", {}).get("old"))
    return old and _present(host_id, "route").exists()


def proxy_since(host_id: int) -> dict[str, int]:
    """Since when (Unix ms) everything in each web proxy of this server is known. A proxy that the
    last scan did not read completely is not in it."""
    scan = last_good_scan(host_id)
    return {
        name.removeprefix("edge."): int(datetime.fromisoformat(known).timestamp() * 1000)
        for name, probe in (scan.probes if scan else {}).items()
        if (known := probe.get("known_since"))
    }


def _visitors_of(route: Any) -> set[int | None]:
    """The environments behind one site ({None}: nobody knows)."""
    if route.status.get("serves_nobody") or route.status.get("absent"):
        return set()
    odoos = [
        r.target for r in route.relations_out.all()
        if r.kind == "routes_to" and r.basis in ROUTE_BASES
        and r.last_scan_id == route.last_scan_id
    ]  # fmt: skip
    return set().union(*(odoo.certain_environments() for odoo in odoos)) or {None}


def _behind(host_id: int, source: Source) -> set[int | None]:
    """The environments of every runtime on this server with this source: a container's name may
    have moved to another one while the runtime that had it is still adopted."""
    out: set[int | None] = set()
    for runtime in _present(host_id, "runtime"):
        if _odoo(runtime.attributes, runtime.status) == source:
            out |= runtime.certain_environments()
    return out


def for_subject(
    host_id: int, environment_id: int | None, may_read: Callable[[set[int | None]], bool]
) -> list[Source]:
    """The sources of a server (no environment) or of one environment. What belongs to the whole
    server, or to a runtime that serves other environments too, is offered only when `may_read`
    says the person may read every environment in it (decision 0170 point 4)."""
    runtimes = _resources(host_id, "runtime", None)
    if environment_id:
        runtimes = runtimes.filter(
            relations_out__kind="serves", relations_out__target__environment_id=environment_id
        ).distinct()
    odoo = [
        source
        for r in runtimes
        if (source := _odoo(r.attributes, r.status))
        and not _several(r.status)
        and (
            not environment_id
            or (behind := _behind(host_id, source)) == {environment_id}
            or may_read(behind)
        )
    ]
    proxy = not environment_id or may_read(proxy_users(host_id) | {environment_id})
    postgres = not environment_id or may_read(postgresql_users(host_id))
    flavors = {r.flavor for r in _resources(host_id, "route", None)} if proxy else set()
    since = None if may_read({None}) else proxy_since(host_id)  # administrators read every line
    if since is not None:
        flavors &= since.keys()
    return _assemble(
        odoo, flavors, with_agent=not environment_id, with_postgres=postgres, since=since
    )


def for_hosts(host_ids: list[int]) -> dict[int, list[Source]]:
    """The sources of a page of servers, from one query."""
    rows = apps.get_model("discovery", "Resource").objects.filter(
        host_id__in=host_ids, state="adopted", kind__in=("runtime", "route")
    )
    odoo: dict[int, list[Source]] = {h: [] for h in host_ids}
    flavors: dict[int, set[str]] = {h: set() for h in host_ids}
    for host, kind, attributes, status, flavor in rows.values_list(
        "host_id", "kind", "attributes", "status", "flavor"
    ):
        if kind == "route":
            flavors[host].add(flavor)
        elif (source := _odoo(attributes, status)) and not _several(status):
            odoo[host].append(source)
    return {h: _assemble(odoo[h], flavors[h], with_agent=True) for h in host_ids}
