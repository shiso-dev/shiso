"""Turn the four `discover.*` outputs of one host into resources and relations. No database.

Identity keys (decision 0040), all text:
- systemd runtime `h<host>:systemd:<unit>`, Compose runtime `h<host>:compose:<project>/<service>`
  (never the container ID);
- PostgreSQL server `pg@<location>:<port>`, database `pg@<location>:<port>/<name>`, where the
  location is the endpoint as resolved (`h<host>` for localhost, `h<host>/<project>/<service>` for
  a Compose service, otherwise the host name as written);
- filestore `h<host>:fs:<path>`, route `h<host>:<proxy kind>:<server name>`.
"""

import re
from dataclasses import dataclass, field
from typing import Any

LOCAL = frozenset({"", "localhost", "127.0.0.1", "::1", "False"})
PORT_IN_URL = re.compile(r"^(?:[a-z]+://)?(?P<host>[^/:]+|\[[^\]]+\])(?::(?P<port>\d+))?(?:/|$)")
CONFIG_FIELDS = frozenset(  # decision 0037: the only config keys that are kept
    {"addons_path", "data_dir", "db_host", "db_port", "db_user", "db_name", "dbfilter", "list_db",
     "http_port", "proxy_mode"}
)  # fmt: skip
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
    blocks: list[dict[str, Any]] = field(default_factory=list)  # every proxy block of a route's
    # name, not stored: the attributes keep the first one, targets and certificates read them all


@dataclass
class Observed:
    resources: dict[Key, Obs] = field(default_factory=dict)
    relations: dict[tuple[str, Key, Key], str] = field(default_factory=dict)  # -> basis
    jobs: list[dict[str, Any]] = field(default_factory=list)
    probes: dict[str, dict[str, Any]] = field(default_factory=dict)

    def add(self, obs: Obs) -> Obs:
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
    return out.add(obs)


def _container_runtime(host: int, c: dict[str, Any], cfgs: dict[str, Any], out: Observed) -> Obs:
    project, service = c.get("project", ""), c.get("service", "")
    odoo = c.get("odoo") or {}
    ev = c.get("evidence") or {}
    obs = Obs(
        "runtime", f"h{host}:compose:{project}/{service}", f"{project}/{service}", "compose",
        {
            "project": project, "service": service, "image": c.get("image"),
            "version": _value(odoo.get("version")), "edition": _value(odoo.get("edition")),
            "ports": c.get("ports") or [], "mounts": c.get("mounts") or [],
            "config": c.get("config"), "env_secret_keys": sorted(c.get("env_secret_keys") or {}),
            "env_odoo_version": {"value": ev.get("env_odoo_version"), "use": "evidence only"},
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
    return out.add(obs)


def _location(host: int, runtime: Obs, pg: dict[tuple[str, str], Obs]) -> tuple[str, str]:
    """(location, basis) of the PostgreSQL endpoint a runtime's db_host names."""
    db_host = str(runtime.attributes.get("db_host") or "")
    if db_host in LOCAL:
        return f"h{host}", "local"
    project = runtime.attributes.get("project")
    if (project, db_host) in pg:
        return f"h{host}/{project}/{db_host}", "compose_service"
    named = [o for k, o in pg.items() if k[1] == db_host]
    reachable = [o for o in named if o.networks & runtime.networks]
    if len(reachable) == 1:  # the name resolves only over a network both containers are on
        return f"h{host}/{reachable[0].attributes['project']}/{db_host}", "shared_network"
    if not runtime.networks and len(named) == 1:  # an agent that did not report networks
        return f"h{host}/{named[0].attributes['project']}/{db_host}", "unique_service_on_host"
    return db_host, "literal"


def _routes(host: int, output: dict[str, Any], out: Observed) -> None:
    certs = {c.get("referenced_by_nginx"): c for c in _items(output, "certificates")}
    for r in _items(output, "routes"):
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


def _is_loopback(url: str) -> bool:
    m = PORT_IN_URL.match(url.strip())
    host = m.group("host").strip("[]") if m else ""
    return host in ("localhost", "::1") or host.startswith("127.")


def _route_targets(out: Observed) -> None:
    runtimes = [o for o in out.resources.values() if o.kind == "runtime"]
    for route in [o for o in out.resources.values() if o.kind == "route"]:
        if route.flavor == "traefik":
            services = {(b.get("project"), b.get("service")) for b in route.blocks}
            hit = [r for r in runtimes if (r.attributes.get("project"), r.attributes.get("service"))
                   in services and r.flavor == "compose"]  # fmt: skip
            basis = "traefik_labels"
        else:
            urls = [u for b in route.blocks for u in b.get("proxy_pass") or []]
            ports = {p for p in map(_port_of, urls) if p}
            hit = [r for r in runtimes if ports & _ports_of(r)]
            # the port alone also fits an Odoo on another machine: then the basis says so
            basis = "proxy_port" if all(map(_is_loopback, urls)) else "proxy_port_elsewhere"
            if len(hit) > 1:
                route.status["ambiguous_runtimes"] = sorted(r.name for r in hit)
                hit = []
        if len(hit) == 1:
            out.relate("routes_to", route, hit[0], basis)


def _ports_of(runtime: Obs) -> set[str]:
    ports = {str(runtime.attributes["http_port"])} if runtime.flavor == "systemd" and (
        runtime.attributes.get("http_port")
    ) else set()  # fmt: skip
    ports |= {
        str(p.get("public")) for p in runtime.attributes.get("ports") or [] if p.get("public")
    }
    return ports


def _databases(host: int, rt: Obs, cfg: dict[str, Any], pg: dict[Key2, Obs], out: Observed) -> None:
    """The PostgreSQL server a runtime uses, the databases it may serve and their filestores."""
    loc, basis = _location(host, rt, pg)
    port = str(rt.attributes.get("db_port") or "5432")
    where = f"{loc}:{port}"
    server = out.add(
        Obs("postgres_server", f"pg@{where}", where, basis, {"endpoint": where}, {},
            ["discover.odoo_files"])
    )  # fmt: skip
    out.relate("uses_server", rt, server, basis)
    stores = {f["database"]: f["path"] for f in _items(cfg, "filestores")}
    for cand in _items(cfg, "database_candidates"):
        name = cand["name"]
        db = out.add(
            Obs("database", f"pg@{where}/{name}", name, "",
                {"verified": False, "label": "unverified", "sources": cand.get("sources", []),
                 "endpoint": where}, {}, ["discover.odoo_files"])
        )  # fmt: skip
        out.relate("serves", rt, db, "database_candidates")
        out.relate("on_server", db, server, basis)
        if name in stores:
            path = stores[name]
            fs = out.add(
                Obs("filestore", f"h{host}:fs:{path}", path, "", {"path": path, "verified": False},
                    {}, ["discover.odoo_files"])
            )  # fmt: skip
            out.relate("stored_in", db, fs, "filestore_name")


def observe(host: int, outputs: dict[str, dict[str, Any]]) -> Observed:
    """`outputs` maps a task type (`discover.systemd`, ...) to its validated output."""
    out = Observed()
    for type_, output in outputs.items():
        short = type_.removeprefix("discover.")
        for name, probe in (output.get("probes") or {}).items():
            out.probes[f"{short}.{name}"] = probe
    cfgs = {c["path"]: c for c in _items(outputs.get("discover.odoo_files", {}), "configs")}
    runtimes = [
        _unit_runtime(host, u, cfgs, out)
        for u in _items(outputs.get("discover.systemd", {}), "units")
        if u.get("status") == "ok"
    ]
    pg: dict[Key2, Obs] = {}
    for c in _items(outputs.get("discover.compose", {}), "containers"):
        if c.get("odoo"):
            runtimes.append(_container_runtime(host, c, cfgs, out))
        elif "postgres" in str(c.get("image", "")):
            project, service = c.get("project", ""), c.get("service", "")
            where = f"h{host}/{project}/{service}:5432"
            server = Obs("postgres_server", f"pg@{where}", where, "compose",
                         {"image": c.get("image"), "project": project, "service": service,
                          "port": "5432"}, {"state": c.get("state")},
                         ["discover.compose"])  # fmt: skip
            server.networks = frozenset(c.get("networks") or [])
            pg[(project, service)] = out.add(server)
    for rt in runtimes:
        path = rt.attributes.get("config_path") or (rt.attributes.get("config") or {}).get(
            "path_on_host"
        )
        cfg = cfgs.get(path or "")
        if cfg is not None and cfg.get("status") == "ok":
            _databases(host, rt, cfg, pg, out)
    edge = outputs.get("discover.edge", {})
    _routes(host, edge, out)
    if (edge.get("routes") or {}).get("truncated"):  # the scan then counts as partial
        out.probes["edge.routes"] = {"status": "error", "detail": "truncated"}
    _route_targets(out)
    out.jobs = _items(edge, "jobs")[:50]
    return out
