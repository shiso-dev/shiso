"""Turn the four `discover.*` outputs of one host into resources and relations. No database.

Identity keys (decision 0040), all text:
- systemd runtime `h<host>:systemd:<unit>`, Compose runtime `h<host>:compose:<project>/<service>`
  (never the container ID), an Odoo container outside Compose `h<host>:container:<name>`;
- PostgreSQL server `pg@<place>:<port>`, database `pg@<place>:<port>/<name>`; what a place is
  stands in `database_server`;
- filestore `h<host>:fs:<path>`, route `h<host>:<proxy kind>:<server name>`.
"""

import re
from dataclasses import dataclass, field
from hashlib import sha256
from typing import Any

from discovery import database_server
from discovery.database_server import Containers

LOCAL = frozenset({"", "localhost", "127.0.0.1", "::1", "False"})
PORT_IN_URL = re.compile(r"^(?:[a-z]+://)?(?P<host>[^/:]+|\[[^\]]+\])(?::(?P<port>\d+))?(?:/|$)")
CONFIG_FIELDS = frozenset(  # decision 0037: the only config keys that are kept
    {"addons_path", "data_dir", "db_host", "db_port", "db_user", "db_name", "dbfilter", "list_db",
     "http_port", "proxy_mode"}
)  # fmt: skip
# Options that say which database or server an Odoo uses: its configuration file then does not. The
# agent sends their names, never a value. (`-D` is where the names of the databases are looked up.)
SHORT_OPTIONS = frozenset({"d", "r", "D"})
LONG_OPTIONS = ("database", "db_host", "db_port", "db_user", "db-filter", "data-dir", "config")
# the options of Odoo's two ports, the current name first, and what it uses without one
MAIN_PORT = (("http_port", "xmlrpc_port"), "8069")
SECOND_PORT = (("gevent_port", "longpolling_port"), "8072")
LOOPBACK = re.compile(r"^(?:localhost|::1|127\.\d{1,3}\.\d{1,3}\.\d{1,3})$")
USUAL_LOOPBACK = re.compile(r"^(?:localhost|127\.0\.0\.1)$")  # another program may have the others
REACHED_BY_LOOPBACK = frozenset({"", "0.0.0.0", "127.0.0.1"})
PROXIES = ("nginx", "caddy", "traefik")
NAMELESS = re.compile(r"^(?:_|:\d+)?$")  # a site for whatever name no other site has
FIXED_NAME = re.compile(r"^(?!_$)[\w-][\w.-]*(?::\d+)?$")  # no pattern, no variable, not "any"
LONGEST_IDENTITY, LONGEST_NAME = 500, 300  # the columns of `Resource` and `PlaceName`
VOLATILE_UNIT = ("active_state", "sub_state", "load_state", "unit_file_state", "main_pid")

Key = tuple[str, str]  # (kind, identity)
Key2 = tuple[str, str]  # (Compose project, service)


@dataclass
class Obs:
    kind: str
    identity: str
    name: str
    flavor: str = ""
    attributes: dict[str, Any] = field(default_factory=dict)
    status: dict[str, Any] = field(default_factory=dict)
    sources: list[str] = field(default_factory=list)  # task types that saw it
    networks: frozenset[str] = frozenset()  # Compose networks; used to resolve names, not stored
    # Of an Odoo, not stored: what the agent read beside its configuration file, and whether
    # something else says which database or server it uses, that nobody can tell from here.
    database: dict[str, Any] | None = None  # None: an older agent
    command_line: bool = False
    container: dict[str, Any] | None = None
    place_name: str = ""  # of a database: `PlaceName`
    formerly: tuple[str, ...] = ()  # the identities a scan before may have given it; not stored
    blocks: list[dict[str, Any]] = field(default_factory=list)  # every proxy block of a route's
    # name, not stored: the attributes keep the first one, targets and certificates read them all
    # Of an Odoo, not stored: where this server's loopback reaches it and nothing else, first the
    # main port (every published one of a container), then the one it opens for its workers.
    ports: set[str] = field(default_factory=set)
    second_ports: set[str] = field(default_factory=set)
    claimed: set[str] = field(default_factory=set)  # every port it has or may have
    usual_ports: list[tuple[str, set[str]]] = field(default_factory=list)  # left to the default,
    # each with the set above it belongs to when no other Odoo may have it
    ports_known: bool = True


def _fitting(text: str) -> str:
    if len(text) <= LONGEST_IDENTITY:
        return text
    return f"{text[:400]} {sha256(text.encode()).hexdigest()}"  # cut, it could be another one's


@dataclass
class Observed:
    resources: dict[Key, Obs] = field(default_factory=dict)
    relations: dict[tuple[str, Key, Key], str] = field(default_factory=dict)  # -> basis
    jobs: list[dict[str, Any]] = field(default_factory=list)
    probes: dict[str, dict[str, Any]] = field(default_factory=dict)

    def add(self, obs: Obs) -> Obs:
        obs.identity, obs.place_name = _fitting(obs.identity), _fitting(obs.place_name)
        obs.name = obs.name[:LONGEST_NAME]
        return self.resources.setdefault((obs.kind, obs.identity), obs)

    def relate(self, kind: str, source: Obs, target: Obs, basis: str) -> None:
        self.relations[(kind, (source.kind, source.identity), (target.kind, target.identity))] = (
            basis
        )


def _items(output: dict[str, Any], key: str) -> list[dict[str, Any]]:
    return list((output.get(key) or {}).get("items") or [])


def _value(v: dict[str, Any] | None) -> dict[str, Any]:
    v = v or {}
    out = {"value": v.get("value", "unknown"), "source": v.get("source", "")}
    if v.get("evidence"):
        out["evidence"] = v["evidence"]
    return out


def _config_attributes(cfg: dict[str, Any]) -> dict[str, Any]:
    fields_ = cfg.get("fields") or {}
    out: dict[str, Any] = {
        "config_path": cfg.get("path"),
        "config_status": cfg.get("status"),
        "version": _value(cfg.get("version")),
        "edition": _value(cfg.get("edition")),
        "secret_keys": sorted(cfg.get("secret_keys") or {}),
        **{k: v for k, v in fields_.items() if k in CONFIG_FIELDS},
    }
    if cfg.get("missing"):
        out["missing_permissions"] = cfg["missing"]
    out["addons"] = [
        {k: a.get(k) for k in ("path", "status", "module_count")} for a in _items(cfg, "addons")
    ]
    out["duplicates"] = _items(cfg, "duplicates")
    return out


def _names_database(command: dict[str, Any] | None) -> bool:
    """Odoo also takes the start of a long option's name (`--db_h`)."""
    names = [str(n) for n in (command or {}).get("option_names") or []]
    return any(
        n in SHORT_OPTIONS or (len(n) > 1 and any(o.startswith(n) for o in LONG_OPTIONS))
        for n in names
    )


def _reads_database(obs: Obs, command: dict[str, Any]) -> None:
    """An older agent sends only the names of the options."""
    obs.database = command.get("database")
    obs.command_line = obs.database is None and _names_database(command)


def _unit_runtime(host: int, unit: dict[str, Any], cfgs: dict[str, Any], out: Observed) -> Obs:
    process = unit.get("process") or {}
    obs = Obs(
        "runtime", f"h{host}:systemd:{unit['unit']}", unit["unit"], "systemd",
        {
            "unit": unit["unit"], "user": unit.get("user"),
            "fragment_path": unit.get("fragment_path"),
            "interpreter": {"argv0": process.get("argv0"), "verified": False},
            "command_secret_options": sorted(process.get("secret_options") or {}),
        },
        {k: unit.get(k) for k in VOLATILE_UNIT if k in unit},
        ["discover.systemd"],
    )  # fmt: skip
    cfg = cfgs.get(process.get("config_path") or "")
    if cfg is not None:
        obs.attributes.update(_config_attributes(cfg))
        obs.sources.append("discover.odoo_files")
    _reads_database(obs, process)
    names = [str(n) for n in process.get("option_names") or []]
    if (
        cfg is None
        or cfg.get("status") != "ok"
        or any(n == "p" or "port" in n and not n.startswith("db") for n in names)
    ):
        obs.ports_known = False
    else:
        listens = {str(p) for p in unit.get("listens") or []}
        _unit_ports(obs, cfg.get("fields") or {}, "workers" in names, listens)
    return out.add(obs)


def _unit_ports(
    obs: Obs, fields_: dict[str, Any], workers_on_command: bool, listens: set[str]
) -> None:
    """The ports of the configuration at which the service really listens (`listens`): at another
    one a site may lead to any program. An older agent does not say so, and then none counts."""
    workers = str(fields_.get("workers") or "")
    # without workers Odoo leaves the second port closed, so anything may listen there
    opens = workers.isdecimal() and int(workers) > 0 and not workers_on_command
    second = obs.second_ports if opens else set[str]()
    for (keys, usual), known in ((MAIN_PORT, obs.ports), (SECOND_PORT, second)):
        own = next((str(fields_[k]) for k in keys if fields_.get(k)), "")
        obs.claimed.add(own or usual)
        if (own or usual) not in listens:
            continue
        if own:
            known.add(own)
        else:
            obs.usual_ports.append((usual, known))


def _container_runtime(host: int, c: dict[str, Any], cfgs: dict[str, Any], out: Observed) -> Obs:
    project, service = c.get("project", ""), c.get("service", "")
    odoo = c.get("odoo") or {}
    ev = c.get("evidence") or {}
    identity, name = f"h{host}:compose:{project}/{service}", f"{project}/{service}"
    if not project and not service:
        identity, name = f"h{host}:container:{c.get('name')}", str(c.get("name"))
    obs = Obs(
        "runtime", identity, name, "compose",
        {
            "project": project, "service": service, "image": c.get("image"),
            "version": _value(odoo.get("version")), "edition": _value(odoo.get("edition")),
            "ports": c.get("ports") or [], "mounts": c.get("mounts") or [],
            "config": c.get("config"), "env_secret_keys": sorted(c.get("env_secret_keys") or {}),
            "env_odoo_version": {"value": ev.get("env_odoo_version"), "use": "evidence only"},
            "folder": (ev.get("labels") or {}).get("com.docker.compose.project.working_dir"),
        },
        {"state": c.get("state"), "container": c.get("name")},
        ["discover.compose"],
    )  # fmt: skip
    path = (c.get("config") or {}).get("path_on_host") or ""
    cfg = cfgs.get(path)
    if cfg is not None:
        keep = {k: v for k, v in _config_attributes(cfg).items() if k not in ("version", "edition")}
        obs.attributes.update(keep)
        obs.sources.append("discover.odoo_files")
    obs.networks = frozenset(c.get("networks") or [])
    # the command may start Odoo with another file than the mounted one, which is the one read here
    named = (c.get("command") or {}).get("config_path")
    other_file = bool(named) and named != (c.get("config") or {}).get("path_in_container")
    _reads_database(obs, c.get("command") or {})
    obs.command_line = obs.command_line or other_file
    obs.container = c
    obs.ports = {
        str(p["public"]) for p in c.get("ports") or []
        if p.get("public") and p.get("type", "tcp") == "tcp"
        and p.get("ip", "") in REACHED_BY_LOOPBACK
    }  # fmt: skip
    obs.claimed = obs.ports
    kept = out.add(obs)  # the first container of the service; the count says there are more
    kept.status["containers"] = kept.status.get("containers", 0) + 1
    return kept


def _as_before(host: int, runtime: Obs, word: str, pg: dict[Key2, Obs]) -> tuple[str, str]:
    """(place, basis) by the names of the Compose services alone: what an older agent allows to
    say of a container, and what the records from before were called by."""
    if word in LOCAL:
        return f"h{host}", "local"
    project = runtime.attributes.get("project")
    if (project, word) in pg:
        return f"h{host}/{project}/{word}", "compose_service"
    named = [o for k, o in pg.items() if k[1] == word]
    reachable = [o for o in named if o.networks & runtime.networks]
    if len(reachable) == 1:  # the name resolves only over a network both containers are on
        return f"h{host}/{reachable[0].attributes['project']}/{word}", "shared_network"
    if not runtime.networks and len(named) == 1:  # an agent that did not report networks
        return f"h{host}/{named[0].attributes['project']}/{word}", "unique_service_on_host"
    return word, "literal"


def _mixed(containers: list[dict[str, Any]]) -> set[Key2]:
    """The Compose services whose containers differ in image or configuration file. The names are
    labels, and an image can bring them itself: then nobody can tell whose a container is."""
    looks: dict[Key2, set[tuple[Any, Any]]] = {}
    for c in containers:
        if any(key := (c.get("project", ""), c.get("service", ""))):
            look = c.get("image"), (c.get("config") or {}).get("path_on_host")
            looks.setdefault(key, set()).add(look)
    return {key for key, found in looks.items() if len(found) > 1}


def _cut_lists(outputs: dict[str, dict[str, Any]], probes: dict[str, dict[str, Any]]) -> None:
    """A list the agent had to cut says nothing about what is not on it: its probe then failed,
    and the scan counts as partial."""
    systemd = outputs.get("discover.systemd", {})
    files = outputs.get("discover.odoo_files", {})
    inner = ("database_candidates", "filestores")
    lists = {
        "systemd.units": [systemd.get("units"), {"truncated": systemd.get("services_truncated")}],
        "compose.docker": [outputs.get("discover.compose", {}).get("containers")],
        "odoo_files.configs": [files.get("configs")] + [
            c.get(k) for c in _items(files, "configs") for k in inner
        ],
        "edge.routes": [outputs.get("discover.edge", {}).get("routes")],
    }  # fmt: skip
    for name, found in lists.items():
        probe = probes.get(name, {})
        if any((x or {}).get("truncated") for x in found) and probe.get("status", "ok") == "ok":
            probes[name] = {**probe, "status": "error", "detail": "truncated"}


def _is_old(outputs: dict[str, dict[str, Any]], probes: dict[str, dict[str, Any]]) -> bool:
    """Whether the agent is too old to say what the web proxy's log depends on: what it did not
    read of a proxy, and where an Odoo that runs listens."""
    proxies = [probes.get(f"edge.{kind}", {}) for kind in PROXIES]
    units = _items(outputs.get("discover.systemd", {}), "units")
    could = probes.get("systemd.cmdline", {}).get("status", "ok") == "ok"
    return any(p.get("status") == "ok" and "unread" not in p for p in proxies) or (
        could and any(u.get("process_status") == "ok" and "listens" not in u for u in units)
    )


def _routes(host: int, output: dict[str, Any], out: Observed) -> None:
    certs = {c.get("referenced_by_nginx"): c for c in _items(output, "certificates")}
    for r in _items(output, "routes"):
        if "unread" in r:  # no site: the agent's word on what it did not read of this proxy
            probe = out.probes.get(f"edge.{r['kind']}", {})
            out.probes[f"edge.{r['kind']}"] = {**probe, "unread": r["unread"]}
        for name in r.get("server_names") or []:
            attrs: dict[str, Any] = {
                k: r[k] for k in (
                    "file", "listen", "proxy_pass", "ssl_certificate", "router", "rule",
                    "entrypoints", "cert_resolver", "service_port", "project", "service",
                ) if k in r
            }  # fmt: skip
            route = out.add(Obs("route", f"h{host}:{r['kind']}:{name}", name, r["kind"],
                                {"server_name": name, **attrs}, {}, ["discover.edge"]))  # fmt: skip
            route.blocks.append(r)
            _certificates(route, r, certs)


def _certificates(route: Obs, block: dict[str, Any], certs: dict[Any, dict[str, Any]]) -> None:
    """One `status["certificates"]` entry for every certificate path any block of the name uses."""
    for path in block.get("ssl_certificate") or []:
        found = route.status.setdefault("certificates", [])
        if any(c["referenced"] == path for c in found):
            continue
        cert = certs.get(path, {"status": "unread"})
        found.append({"referenced": path} | {
            k: cert.get(k) for k in ("path", "status", "subject", "issuer", "dns_names",
                                     "not_before", "not_after")
        })  # fmt: skip


def _port_of(url: str) -> str:
    m = PORT_IN_URL.match(url.strip())
    return (m.group("port") or "") if m else ""


def _is_loopback(url: str, which: re.Pattern[str] = LOOPBACK) -> bool:
    m = PORT_IN_URL.match(url.strip())
    return bool(m and which.match(m.group("host").strip("[]")))


def _own_ports(runtimes: list[Obs]) -> None:
    """A usual port is one Odoo's own only when no other one here has it or may have it."""
    if not all(r.ports_known for r in runtimes):
        return
    for r in runtimes:
        for port, known in r.usual_ports:
            if not any(port in o.claimed for o in runtimes if o is not r):
                known.add(port)


def _service(runtime: Obs) -> tuple[Any, Any]:
    return runtime.attributes.get("project"), runtime.attributes.get("service")


def _odoo_of(block: dict[str, Any], runtimes: list[Obs]) -> Obs | None:
    """The one Odoo of this server that everything in a block leads to. A block for any name, or
    for a pattern, answers for sites nobody can list."""
    if not all(FIXED_NAME.match(_site_name(n)) for n in block["server_names"]):
        return None
    if block["kind"] == "traefik":
        service = (block.get("project"), block.get("service"))
        if block.get("upstreams") or not all(service):
            return None
        hit = [r for r in runtimes if r.flavor == "compose" and _service(r) == service]
        return hit[0] if len(hit) == 1 and not hit[0].status.get("mixed") else None
    leads = block.get("upstreams") or []
    ports = {_port_of(u) if _is_loopback(u, USUAL_LOOPBACK) else "" for u in leads}
    # the second port only supports what the main one says
    hit = [r for r in runtimes if ports & r.ports and ports <= r.ports | r.second_ports]
    return (
        hit[0]
        if len(hit) == 1
        and not hit[0].status.get("mixed")
        and not any(ports & r.claimed for r in runtimes if r is not hit[0])
        else None
    )


def _site_name(name: str) -> str:
    """A site's name as another one's redirect gives it (Caddy writes the scheme and the port)."""
    scheme, _, rest = name.lower().rpartition("://")
    usual = {"https": ":443", "http": ":80"}.get(scheme, "")
    return (rest.removesuffix(usual) if usual else rest).removesuffix(".")


class _Sites:
    """The sites of one kind of proxy whose agent says what it read: which Odoo all of each site
    leads to. One that only redirects belongs to the Odoo of the site it redirects to."""

    def __init__(self, routes: list[Obs], runtimes: list[Obs]) -> None:
        self.runtimes = runtimes
        self.named: dict[str, list[Obs]] = {}
        for route in routes:
            self.named.setdefault(_site_name(route.name), []).append(route)

    def _serves(self, route: Obs) -> list[Obs | None]:
        blocks = [b for b in route.blocks if b.get("redirects") is None]
        return [_odoo_of(b, self.runtimes) for b in blocks]

    def _redirects(self, route: Obs) -> set[str]:
        """Other names, and the site's own when that is all it does."""
        own = _site_name(route.name)
        to = {_site_name(n) for b in route.blocks for n in b.get("redirects") or []}
        to = {own if n == "$host" and not NAMELESS.match(own) else n for n in to}
        return to if to == {own} and not self._serves(route) else to - {own}

    def _behind(self, name: str, asking: Obs) -> list[Obs | None]:
        """What every other site of this name serves; None for one that sends on again."""
        others = [r for r in self.named.get(name, []) if r is not asking]
        if NAMELESS.match(name) or not others:
            return [None]
        return [
            odoo for r in others
            for odoo in ((self._serves(r) or [None]) if not self._redirects(r) else [None])
        ]  # fmt: skip

    def odoo(self, route: Obs) -> tuple[Obs, str] | None:
        serves = self._serves(route)
        to = [odoo for name in self._redirects(route) for odoo in self._behind(name, route)]
        found = serves + to
        first = found[0] if found else None
        if first is None or any(odoo is not first for odoo in found):
            return None
        direct = "traefik_labels" if route.flavor == "traefik" else "proxy_port"
        return first, direct if serves else "redirect"


def _probable_odoo(route: Obs, runtimes: list[Obs]) -> tuple[Obs, str] | None:
    """The Odoo that a site's port or container points to, whatever else the site does."""
    runtimes = [r for r in runtimes if not r.status.get("mixed")]
    if route.flavor == "traefik":
        services = {(b.get("project"), b.get("service")) for b in route.blocks} - {("", "")}
        hit = [r for r in runtimes if r.flavor == "compose" and _service(r) in services]
        return (hit[0], "traefik_labels") if len(hit) == 1 else None
    urls = [u for b in route.blocks for u in b.get("upstreams") or b.get("proxy_pass") or []]
    ports = {p for p in map(_port_of, urls) if p}
    hit = [r for r in runtimes if ports & (_ports_of(r) | r.ports)]
    if len(hit) > 1:
        route.status["ambiguous_runtimes"] = sorted(r.name for r in hit)
    if len(hit) != 1:
        return None
    # the port alone also fits an Odoo on another machine: then the basis says so
    return hit[0], "proxy_port" if all(map(_is_loopback, urls)) else "proxy_port_elsewhere"


def _route_targets(out: Observed) -> None:
    runtimes = [o for o in out.resources.values() if o.kind == "runtime"]
    routes = [o for o in out.resources.values() if o.kind == "route"]
    told = {f for f in PROXIES if "unread" in out.probes.get(f"edge.{f}", {})}
    if told:
        _own_ports(runtimes)
    for flavor in {r.flavor for r in routes}:
        same = [r for r in routes if r.flavor == flavor]
        sites = _Sites(same, runtimes)
        for route in same:
            if flavor not in told:  # an older agent
                found = _probable_odoo(route, runtimes)
            elif not (found := sites.odoo(route)):
                if NAMELESS.match(route.name):
                    if all(b.get("redirects") == [] for b in route.blocks):
                        route.status["serves_nobody"] = True
                elif found := _probable_odoo(route, runtimes):
                    found = found[0], found[1].removesuffix("_elsewhere") + "_elsewhere"
            if found:
                out.relate("routes_to", route, *found)
            route.status["behind"] = _behind(route, found, out) if flavor in told else None


def _behind(route: Obs, found: tuple[Obs, str] | None, out: Observed) -> list[str] | None:
    """Whose visitors a site has: its Odoo with the databases that serves, nobody ([]), or None
    when that is not known. `ingest` compares it with the scan before."""
    if route.status.get("serves_nobody"):
        return []
    if found is None or found[1].endswith("_elsewhere"):
        return None
    odoo = found[0]
    databases = [
        target[1] for kind, source, target in out.relations
        if kind == "serves" and source == (odoo.kind, odoo.identity)
    ]  # fmt: skip
    return sorted([odoo.identity, *databases]) if databases else None


def _ports_of(runtime: Obs) -> set[str]:
    ports = {str(runtime.attributes["http_port"])} if runtime.flavor == "systemd" and (
        runtime.attributes.get("http_port")
    ) else set()  # fmt: skip
    ports |= {
        str(p.get("public")) for p in runtime.attributes.get("ports") or [] if p.get("public")
    }
    return ports


def _server(where: str, basis: str, c: dict[str, Any] | None) -> Obs:
    if c is None:
        return Obs("postgres_server", f"pg@{where}", where, basis, {"endpoint": where}, {},
                   ["discover.odoo_files"])  # fmt: skip
    port = where.rpartition(":")[2]
    attributes = {"image": c.get("image"), "project": c.get("project", ""),
                  "service": c.get("service", ""), "port": port}  # fmt: skip
    status = {"state": c.get("state"), "container": c.get("name")}
    server = Obs("postgres_server", f"pg@{where}", where, "compose", attributes, status,
                 ["discover.compose"])  # fmt: skip
    server.networks = frozenset(c.get("networks") or [])
    return server


def _databases(
    host: int, rt: Obs, cfg: dict[str, Any], pg: dict[Key2, Obs], containers: Containers,
    out: Observed,
) -> None:  # fmt: skip
    """The PostgreSQL server a runtime uses, the databases it may serve and their filestores."""
    fields_ = cfg.get("fields") or {}
    known = not rt.command_line and not cfg.get("unclear")
    said = database_server.said(rt.database or {}, fields_, known=known)
    service = rt.identity.partition(":")[2]
    written = str(fields_.get("db_host") or "")
    before = _as_before(host, rt, written, pg)
    place, basis, container = database_server.locate(containers, service, rt.container, said.host)
    older = rt.database is None and "endpoints" not in (rt.container or {})
    if rt.container is not None and older and before[1] not in ("local", "literal"):
        place, basis = before  # the Compose service of this name
    where = f"{place}:{said.port}"
    old = [before[0], database_server.locate(Containers(host), service, rt.container, written)[0]]
    if basis == "container" and database_server.address_of(said.host):
        old = []  # a container's address may have been another one's before
    port = str(fields_.get("db_port") or "5432")
    formerly = [f"pg@{o}:{port}" for o in dict.fromkeys(old) if f"{o}:{port}" != where]
    server = _server(where, basis, container)
    server = out.add(server)
    server.formerly = server.formerly or tuple(formerly)
    # what the file says is kept as found, but nobody can tell whether it is what the service uses
    link = basis if said.known else "command_line"
    out.relate("uses_server", rt, server, link + (database_server.MORE if said.more else ""))
    stores = {f["database"]: f["path"] for f in _items(cfg, "filestores")}
    found = {c["name"]: c.get("sources", []) for c in _items(cfg, "database_candidates")}
    called = database_server.place_name(place, basis, service, rt.container, said.host)
    names = said.names or []
    served = {n: s for n, s in found.items() if n in names or s != ["db_name"]}
    for name, sources in (dict.fromkeys(names, ["options"]) | served).items():
        db = Obs("database", f"pg@{where}/{name}", name, "",
                 {"verified": False, "label": "unverified", "sources": sources,
                  "endpoint": where}, {}, ["discover.odoo_files"])  # fmt: skip
        db.place_name = f"{called}:{said.port}/{name}" if called else ""
        db = out.add(db)
        db.formerly = db.formerly or tuple(f"{o}/{name}" for o in formerly)
        out.relate("serves", rt, db, "database_candidates")
        out.relate("on_server", db, server, basis)
        if name in stores:
            path = stores[name]
            fs = out.add(
                Obs("filestore", f"h{host}:fs:{path}", path, "", {"path": path, "verified": False},
                    {}, ["discover.odoo_files"])
            )  # fmt: skip
            out.relate("stored_in", db, fs, "filestore_name")


def _containers(
    containers: Containers, cfgs: dict[str, Any], out: Observed
) -> tuple[list[Obs], dict[Key2, Obs]]:
    """The Odoo containers, and the PostgreSQL ones of an older agent by project and service."""
    runtimes, pg = [], dict[Key2, Obs]()
    mixed = _mixed(containers.items)
    for c in containers.items:
        if c.get("odoo"):
            runtimes.append(rt := _container_runtime(containers.host, c, cfgs, out))
            if (c.get("project", ""), c.get("service", "")) in mixed:
                rt.status["mixed"] = True
        elif c.get("postgres") or "postgres" in str(c.get("image", "")):
            server = out.add(_server(f"{containers.place(c)}:5432", "compose", c))
            if "endpoints" not in c:  # an older agent
                pg[(c.get("project", ""), c.get("service", ""))] = server
    return runtimes, pg


def observe(host: int, outputs: dict[str, dict[str, Any]]) -> Observed:
    """`outputs` maps a task type (`discover.systemd`, ...) to its validated output."""
    out = Observed()
    for type_, output in outputs.items():
        short = type_.removeprefix("discover.")
        for name, probe in (output.get("probes") or {}).items():
            out.probes[f"{short}.{name}"] = probe
    _cut_lists(outputs, out.probes)
    cfgs = {c["path"]: c for c in _items(outputs.get("discover.odoo_files", {}), "configs")}
    runtimes = [
        _unit_runtime(host, u, cfgs, out)
        for u in _items(outputs.get("discover.systemd", {}), "units")
        if u.get("status") == "ok"
    ]
    compose = outputs.get("discover.compose", {})
    whole = not (compose.get("containers") or {}).get("truncated")
    containers = Containers(host, _items(compose, "containers"), whole)
    odoos, pg = _containers(containers, cfgs, out)
    runtimes += odoos
    for rt in runtimes:
        path = rt.attributes.get("config_path") or (rt.attributes.get("config") or {}).get(
            "path_on_host"
        )
        cfg = cfgs.get(path or "")
        if cfg is not None and cfg.get("status") == "ok":
            _databases(host, rt, cfg, pg, containers, out)
    edge = outputs.get("discover.edge", {})
    _routes(host, edge, out)
    if _is_old(outputs, out.probes):
        out.probes["agent"] = {"status": "ok", "old": True}
    _route_targets(out)
    out.jobs = _items(edge, "jobs")[:50]
    return out
