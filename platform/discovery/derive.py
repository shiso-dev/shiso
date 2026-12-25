"""Correlation that depends on the database and is redone on every scan: which databases a runtime
serves, who shares a PostgreSQL server, and whether either is shared between environments.

V1P10 (decision 0113, amended by 0116): sharing is judged per environment. A runtime or server
lists its `members` (the distinct environments of the databases it serves or holds, each with its
project and client). `isolation` is one of:

- `own`: exactly one environment and every database assigned;
- `unknown`: at most one environment and some database not assigned yet, or nothing on it;
- `needs_separation`: more than one environment on an Odoo runtime; on a PostgreSQL server,
  more than one environment across projects, across hosts or with an unassigned database;
- `same_project_not_approved` (server only): more than one environment of one project, every
  member runtime on the server's host, no approval recorded (approvals arrive with M06).

`shared` keeps its old type: true when there is more than one member, false for `own`, otherwise
"unknown". A runtime's `scope` lists each served database with its environment and client;
`affected_scope` and `clients` follow it. Assigning, moving or releasing a database re-derives the
runtimes that serve it and the PostgreSQL servers involved (`rederive_servers`).
"""

from collections.abc import Iterable
from typing import Any

from django.db.models import Q

from discovery.models import Relation, Resource, Scan
from discovery.observation import saw_everything

K = Relation.Kind


def _members(databases: Iterable[Resource]) -> tuple[list[dict[str, int]], bool]:
    """(the distinct environments of the databases, whether any database has none yet)."""
    dbs = list(databases)
    envs = {d.environment_id: d.environment for d in dbs if d.environment}
    members = [
        {"environment": e.pk, "project": e.project_id, "client": e.client_id}
        for e in sorted(envs.values(), key=lambda e: e.pk)
    ]
    return members, any(d.environment_id is None for d in dbs)


def _shared(members: list[dict[str, int]], isolation: str) -> bool | str:
    if len(members) > 1:
        return True
    return False if isolation == "own" else "unknown"


def _served(current: Any, runtimes: Any) -> list[Resource]:
    return [
        x.target
        for x in current.filter(source__in=runtimes, kind=K.SERVES).select_related(
            "target__environment"
        )
    ]


def _runtime(r: Resource, current: Any) -> dict[str, Any]:
    dbs = _served(current, [r])
    members, unassigned = _members(dbs)
    if len(members) > 1:
        isolation = "needs_separation"
    elif members and not unassigned:
        isolation = "own"
    else:
        isolation = "unknown"
    return {
        "databases": sorted(d.name for d in dbs),
        "databases_label": "unverified",
        "affected_scope": sorted(d.name for d in dbs),
        "scope": sorted(
            (
                {
                    "database": d.name,
                    "environment": d.environment_id,
                    "client": d.environment.client_id if d.environment else None,
                }
                for d in dbs
            ),
            key=lambda e: e["database"],
        ),
        "multi_database": len(dbs) > 1,
        "clients": sorted({m["client"] for m in members}),
        "members": members,
        "isolation": isolation,
        "shared": _shared(members, isolation),
    }


def _elsewhere(r: Resource) -> bool:
    """Whether another record may be the same PostgreSQL server, and nothing here can tell: another
    server's services name the same private address or name, or something reaches this server by
    another address of its own ("::1", or the one in a network of its containers)."""
    own = Q(flavor="gateway") | Q(identity__startswith=f"pg@h{r.host_id}/::1:")
    if r.flavor == "gateway" or r.identity.startswith(f"pg@h{r.host_id}/::1:"):
        return True
    servers = Resource.objects.filter(kind=Resource.Kind.POSTGRES_SERVER)
    if r.flavor == "local":
        port = r.identity.rpartition(":")[2]
        ends = servers.filter(own, host=r.host_id)
        if saw_everything(r.host_id, r.last_scan.probes):  # what it did not see is gone
            ends = ends.filter(last_scan__gte=r.last_scan_id)
        return ends.filter(identity__endswith=f":{port}").exists()
    word = r.identity.removeprefix(f"pg@h{r.host_id}/")
    same = servers.filter(flavor="literal").exclude(host=r.host_id)
    return (
        r.flavor == "literal"
        and word != r.identity
        and same.filter(identity__endswith=f"/{word}").exists()
    )


def _server(r: Resource, current: Any) -> dict[str, Any]:
    """Members: the environments of the databases on the server and of what the runtimes that use
    it serve. Every database found on either side without an environment is an unknown member."""
    on = [
        x.source
        for x in current.filter(target=r, kind=K.ON_SERVER).select_related("source__environment")
    ]
    users = [
        x.source for x in current.filter(target=r, kind=K.USES_SERVER).select_related("source")
    ]
    members, unassigned = _members([*on, *_served(current, users)])
    serving = {
        x.source for x in current.filter(target__in=on, kind=K.SERVES).select_related("source")
    }
    same_host = all(u.host_id == r.host_id for u in {*users, *serving})
    if len(members) > 1:
        one_project = len({m["project"] for m in members}) == 1
        approvable = one_project and same_host and not unassigned
        isolation = "same_project_not_approved" if approvable else "needs_separation"
    elif len(members) == 1 and not unassigned:
        isolation = "own"
    else:
        isolation = "unknown"
    if isolation == "own" and _elsewhere(r):
        isolation = "unknown"
    return {
        "shared_by": sorted(u.name for u in users),
        "members": members,
        "isolation": isolation,
        "shared": _shared(members, isolation),
    }


def derive(scan: Scan, resources: Iterable[Resource]) -> None:
    current = Relation.objects.filter(last_scan=scan)
    for r in resources:
        if r.kind == Resource.Kind.RUNTIME:
            r.derived = _runtime(r, current)
        elif r.kind == Resource.Kind.POSTGRES_SERVER:
            r.derived = _server(r, current)
        else:
            continue
        r.save(update_fields=["derived"])


def dependents(databases: Iterable[int]) -> Q:
    """The runtimes that serve these databases, the PostgreSQL servers they are on and the servers
    those runtimes use."""
    runtimes = Relation.objects.filter(target__in=databases, kind=K.SERVES).values("source")
    servers = Relation.objects.filter(
        Q(source__in=databases, kind=K.ON_SERVER) | Q(source__in=runtimes, kind=K.USES_SERVER)
    ).values("target")
    return Q(pk__in=runtimes) | Q(pk__in=servers)


def rederive_servers(database: Resource) -> None:
    """After a database was assigned, moved or released: refresh what depends on it."""
    for r in Resource.objects.filter(dependents([database.pk])).select_related("last_scan"):
        derive(r.last_scan, [r])
