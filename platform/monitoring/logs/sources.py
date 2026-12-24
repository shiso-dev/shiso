"""Which logs a subject has, from what discovery adopted. A source is a key the screen shows and the
{kind, ref} the agent reads; nothing here comes from the browser except the key."""

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from functools import cache
from typing import Any

from django.apps import apps
from django.utils import timezone

from discovery import visitors
from discovery.observation import clock_ahead, last_good_scan

AGENT_UNIT = "shiso-agent.service"  # amendment 0177: the agent's own log is a source of a server
POSTGRES = "/var/log/postgresql/*.log"  # the newest match is read
# Nginx writes its error log in the server's own time without a zone, which is read as UTC: a line
# may look up to 14 hours later than it is
NO_ZONE_MS = {"proxy_error": 24 * 3600 * 1000}
# how long the address of a removed site may still lead to the server, and how long a database or a
# service counts that is no longer used there
GONE_SITE_DAYS = 30
STILL = datetime.max.replace(tzinfo=UTC)  # the end of what has none
CLOCK_SLACK = 300  # seconds a server's clock may differ, as in the agent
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
    # With `since`: nor one after it. Its time is still to come on the server, so its clock was
    # wrong when it was written.
    # shortcut: such a line is shown once that time has come, if the file still has it. A record of
    # the server's clock would close that.
    until: int = field(default=0, compare=False)

    def shown(self) -> dict[str, str]:
        return {"key": self.key, "label": self.label}


MayRead = Callable[[set[int | None]], bool]  # may this person read all of these environments?


def _ms(at: datetime) -> int:
    return int(at.timestamp() * 1000)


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
    until: int = 0,
) -> list[Source]:
    """`since` of each proxy, and `until`: for a person who does not read every line."""
    out = list(odoo)
    if with_postgres:
        pg = f"Add {POSTGRES} to allow_log_paths in /etc/shiso-agent/helper.toml."
        out.append(Source("postgres", "PostgreSQL", "file", POSTGRES, pg))
    for flavor in sorted(flavors & set(PROXY_FILES)):
        for key, label, ref in PROXY_FILES[flavor]:
            setup = f"Add {ref} to allow_log_paths in /etc/shiso-agent/helper.toml."
            later = NO_ZONE_MS.get(key, 0)
            limits = (since[flavor] + later, until + later) if since else (0, 0)
            out.append(Source(key, label, "file", ref, setup, *limits))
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


def _ends(gone: object) -> datetime:
    """Until when something counts that is known to be gone since then (a time), or is not."""
    if not isinstance(gone, str):
        return STILL
    return datetime.fromisoformat(gone) + timedelta(days=GONE_SITE_DAYS)


def proxy_visitors(host_id: int) -> dict[int | None, datetime]:
    """The environments whose visitors may be in this server's web proxy log since `proxy_since`,
    and until when: those of every site, database and Odoo service on the server (`STILL`), and for
    `GONE_SITE_DAYS` of a removed site, of a database that no service there uses any more and of a
    service that is no longer found. None stands for anybody's, which leaves the log to
    administrators: a database nobody assigned, an Odoo service whose databases are unknown, a site
    that does not lead to an Odoo here, or no last scan that read everything."""
    until: dict[int | None, datetime] = {}
    whose = cache(visitors.whose)
    flavors = set()

    def count(who: visitors.Who, ends: datetime) -> None:
        for environment in who:
            until[environment] = max(ends, until.get(environment, ends))

    for row in [*_present(host_id, "database"), *_present(host_id, "runtime")]:
        unused = row.status.get("unused")
        count(visitors.left(row) | whose(row) if unused else whose(row), _ends(unused))
    # one that nobody had accepted is gone at once, and its links may no longer say whose it was
    for row in visitors.unused(host_id).filter(state="gone"):
        count(visitors.left(row), _ends(row.status["unused"]))
    for site in visitors.sites(host_id):
        if absent := site.status.get("absent"):
            # True: no scan is certain yet that it is gone
            ends, who = _ends(absent), site.status.get("visitors", [None])
        elif site.state != "gone":
            flavors.add(site.flavor)
            ends, who = STILL, visitors.visitors(site, whose)
        else:
            continue
        count(who, ends)
    if last_good_scan(host_id) is None or not flavors <= proxy_since(host_id).keys():
        until[None] = STILL
    return until


def proxy_users(host_id: int) -> set[int | None]:
    """Whose visitors there may be in the log of this server's web proxy today."""
    now = timezone.now()
    return {who for who, until in proxy_visitors(host_id).items() if until > now}


def others_until(host_id: int, may_read: MayRead) -> datetime | None:
    """Until when the web proxy's log has visitors this person may not read about. If that is still
    to come the log is closed to them, and if not they read what was written later."""
    last_first = sorted(proxy_visitors(host_id).items(), key=lambda who: who[1], reverse=True)
    return next((until for who, until in last_first if not may_read({who})), None)


def proxy_opens_at(host_id: int, may_read: MayRead) -> datetime | None:
    """When the web proxy's log opens to a person for whom only what left the server closes it."""
    until = others_until(host_id, may_read)
    waits = until and timezone.now() < until < STILL
    return until if waits and _resources(host_id, "route", None).exists() else None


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
        name.removeprefix("edge."): _ms(datetime.fromisoformat(known))
        for name, probe in (scan.probes if scan else {}).items()
        if (known := probe.get("known_since"))
    }


def _behind(host_id: int, source: Source) -> tuple[set[int | None], datetime | None]:
    """The environments of every runtime on this server with this source: a container's name may
    have moved to another one while the runtime that had it is still adopted. And since when it is
    theirs, if it was somebody else's before."""
    out: set[int | None] = set()
    since: list[datetime] = []
    for runtime in _present(host_id, "runtime"):
        if _odoo(runtime.attributes, runtime.status) == source:
            out |= runtime.certain_environments()
            links = runtime.relations_out.filter(kind="serves", last_scan=runtime.last_scan_id)
            since += links.exclude(since=None).values_list("since", flat=True)
    return out, max(since, default=None)


def _own_odoo(
    host_id: int, environment_id: int, sources: list[Source], may_read: MayRead
) -> list[Source]:
    """The Odoo logs of an environment that this person may read. Lines from before a service was
    its own are left out for whoever does not read everybody's."""
    out, everything = [], may_read({None})
    ahead = clock_ahead(host_id)
    present = _ms(timezone.now() + ahead) + CLOCK_SLACK * 1000
    for source in sources:
        behind, since = _behind(host_id, source)
        if behind != {environment_id} and not may_read(behind):
            continue
        if since and not everything:
            source = replace(source, since=_ms(since + ahead), until=present)
        out.append(source)
    return out


def for_subject(host_id: int, environment_id: int | None, may_read: MayRead) -> list[Source]:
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
        if (source := _odoo(r.attributes, r.status)) and not _several(r.status)
    ]
    if environment_id:
        odoo = _own_odoo(host_id, environment_id, odoo, may_read)
    postgres = not environment_id or may_read(postgresql_users(host_id))
    flavors = {r.flavor for r in _resources(host_id, "route", None)}
    since, present = None, 0
    if not may_read({None}):  # administrators read every line
        since, now, ahead = proxy_since(host_id), timezone.now(), clock_ahead(host_id)
        others = others_until(host_id, may_read)
        flavors &= since.keys() if others is None or others <= now else set()
        if flavors and others:
            since = {flavor: max(known, _ms(others + ahead)) for flavor, known in since.items()}
        present = _ms(now + ahead) + CLOCK_SLACK * 1000
    return _assemble(
        odoo, flavors, with_agent=not environment_id, with_postgres=postgres, since=since,
        until=present,
    )  # fmt: skip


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
