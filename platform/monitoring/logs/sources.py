"""Which logs a subject has, from what discovery adopted. A source is a key the screen shows and the
{kind, ref} the agent reads; nothing here comes from the browser except the key."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from django.apps import apps
from django.db.models import F, Q

AGENT_UNIT = "shiso-agent.service"  # amendment 0177: the agent's own log is a source of a server
POSTGRES = "/var/log/postgresql/*.log"  # the newest match is read
ROUTE_BASES = ("proxy_port", "traefik_labels")  # a route that leads to an Odoo of this server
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


def _assemble(
    odoo: list[Source], flavors: set[str], *, with_agent: bool, with_postgres: bool = True
) -> list[Source]:
    out = list(odoo)
    if with_postgres:
        pg = f"Add {POSTGRES} to allow_log_paths in /etc/shiso-agent/helper.toml."
        out.append(Source("postgres", "PostgreSQL", "file", POSTGRES, pg))
    for flavor in sorted(flavors & set(PROXY_FILES)):
        for key, label, ref in PROXY_FILES[flavor]:
            setup = f"Add {ref} to allow_log_paths in /etc/shiso-agent/helper.toml."
            out.append(Source(key, label, "file", ref, setup))
    if with_agent:
        setup = _setup(AGENT_UNIT, "allow_log_units")
        out.append(Source("agent", "SHISO agent", "journal", AGENT_UNIT, setup))
    return out


def _present(host_id: int, kind: str) -> Any:
    """What the scans found on this server and did not find gone, adopted or not."""
    rows = apps.get_model("discovery", "Resource").objects.filter(host_id=host_id, kind=kind)
    return rows.exclude(state="gone")


def environments_on(host_id: int) -> set[int | None]:
    """The environments of every database known on this server. None stands for one nobody
    assigned (not adopted yet, or left out), for an Odoo service whose databases are unknown and
    for a site of the web proxy that does not lead to an Odoo here: it may be anybody's."""
    known = set(_present(host_id, "database").values_list("environment_id", flat=True))
    for runtime in _present(host_id, "runtime"):
        known |= runtime.certain_environments()
    linked = Q(relations_out__kind="routes_to", relations_out__basis__in=ROUTE_BASES)
    current = linked & Q(relations_out__last_scan_id=F("last_scan_id"))
    routes = _present(host_id, "route")
    if routes.exclude(pk__in=routes.filter(current).values("pk")).exists():
        known.add(None)
    return known


def postgresql_users(host_id: int) -> set[int | None]:
    """The environments that use this server's PostgreSQL. Always unknown for now, which leaves its
    log to administrators: Odoo on another machine may use it, and no scan here shows that."""
    return {None}


def proxy_users(host_id: int) -> set[int | None]:
    """The environments whose visitors are in this server's web proxy log. Always unknown for now,
    which leaves it to administrators: the proxy may serve a site no scan here shows. Once the
    scans know every site, this is `environments_on`."""
    return {None}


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
        and (
            not environment_id
            or (behind := _behind(host_id, source)) == {environment_id}
            or may_read(behind)
        )
    ]
    proxy = not environment_id or may_read(proxy_users(host_id) | {environment_id})
    postgres = not environment_id or may_read(postgresql_users(host_id))
    flavors = {r.flavor for r in _resources(host_id, "route", None)} if proxy else set()
    return _assemble(odoo, flavors, with_agent=not environment_id, with_postgres=postgres)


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
        elif source := _odoo(attributes, status):
            odoo[host].append(source)
    return {h: _assemble(odoo[h], flavors[h], with_agent=True) for h in host_ids}
