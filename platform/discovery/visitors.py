"""Whose visitors a site of the web proxy has: the proxy's log holds them all, so this says who may
read it (`monitoring.logs.sources`).

A scan writes the answer into the site's `status`, as ids of environments that SHISO chose itself:
`visitors`. It joins what the scan before had written, because an administrator may have assigned
the database to somebody else since. Once a scan does not find the site, `visitors` stays as it is
(null in it: anybody's), and `absent` says since when it is known to be gone.

A client may also leave without a site: a service that no scan of the server finds any more, and a
database that no service of the server uses, get `unused` (since when) and `visitors` as well
(null in it: nobody knew whose it was).
"""

from collections.abc import Callable
from functools import cache

from django.db.models import Q, QuerySet

from discovery.models import Relation, Resource, Scan

Who = set[int | None]
# how discovery knows that all of a site leads to one Odoo of this server
ROUTE_BASES = ("proxy_port", "traefik_labels", "redirect")


def sites(host_id: int) -> QuerySet[Resource]:
    rows = Resource.objects.filter(host_id=host_id, kind=Resource.Kind.ROUTE)
    return rows.prefetch_related("relations_out__target")


def _odoos(route: Resource) -> list[Resource]:
    """Where all of the site led to when a scan last found it."""
    return [
        r.target for r in route.relations_out.all()
        if r.kind == "routes_to" and r.basis in ROUTE_BASES
        and r.last_scan_id == route.last_scan_id
    ]  # fmt: skip


def named(resource: Resource) -> Who:
    """The environments the last scan wrote down."""
    return {pk for pk in resource.status.get("visitors") or [] if pk is not None}


def served(odoo: Resource) -> Who:
    """The environments of an Odoo service, and None beside them when it may be another one's: who
    it seemed to be is not forgotten when an administrator says whose it is."""
    environments, doubt = odoo.judged()
    return environments | ({None} if doubt else set())


def visitors(route: Resource, served: Callable[[Resource], Who]) -> Who:
    """The environments behind a site that is there, and those it was known to have. None in the
    answer: nobody knows for certain whose it is. Empty: it refuses every request. `served`: the
    function above, which a caller with many sites keeps the answers of."""
    if route.status.get("serves_nobody"):
        return named(route)
    behind: Who = set().union(*(served(odoo) for odoo in _odoos(route)))
    return named(route) | (behind or {None})


def before(host_id: int) -> dict[int, Who]:
    """Of each site that was there until now, by what the scans before knew of it."""
    known = cache(served)
    return {
        route.pk: visitors(route, known)
        for route in sites(host_id)
        if not route.status.get("absent")
    }


def of_removed(route: Resource, was: Who, scan: Scan) -> list[int | None]:
    """What stays written down for a site that `scan` did not find any more. Before a scan has
    written down whose it was, its database may have been somebody else's, and when its Odoo is
    gone too, another one may have its names."""
    gone = any(odoo.last_scan_id != scan.pk for odoo in _odoos(route))
    unknown = "visitors" not in route.status or (gone and not named(route))
    return list(was | {None} if unknown else was)


def write_down(scan: Scan, were: dict[int, Who]) -> set[str]:
    """Whose visitors the sites have that this scan found. Returns the proxies with a site that
    somebody had who does not have it now. While nobody can tell, they still do."""
    known = cache(served)
    lost = set()
    found = list(sites(scan.host_id).filter(last_scan=scan))
    for route in found:
        now, was = visitors(route, known), were.get(route.pk, set()) - {None}
        if None in now:
            now |= was
        elif was - now:
            lost.add(route.flavor)
        route.status["visitors"] = [pk for pk in now if pk is not None]
    Resource.objects.bulk_update(found, ["status"])
    return lost


def whose(resource: Resource) -> Who:
    """The environments of a database or of an Odoo service as they are assigned now."""
    database = resource.kind == Resource.Kind.DATABASE
    return {resource.environment_id} if database else served(resource)


def left(resource: Resource) -> Who:
    """Whose an unused database or service was when it was last used; None in it: nobody knew."""
    return set(resource.status["visitors"])


def unused(host_id: int) -> QuerySet[Resource]:
    """The databases and services of this server that no scan finds in use any more."""
    return Resource.objects.filter(host_id=host_id, status__has_key="unused")


def unused_before(host_id: int) -> dict[int, Who]:
    """Who had each database and service that was unused until now."""
    return {row.pk: left(row) for row in unused(host_id)}


def write_down_unused(scan: Scan, were: dict[int, Who], since: str | None) -> bool:
    """What `scan` found no use of is unused `since` then; None: the scan may have missed it, and
    what earlier scans wrote down stays. Returns whether something is used again by somebody else
    than before (`were`), or nobody knew by whom: that may have begun at any time since the last
    scan."""
    links = Relation.objects.filter(
        kind=Relation.Kind.SERVES, source__host_id=scan.host_id, last_scan=scan
    )
    rows = Resource.objects.filter(
        host_id=scan.host_id, kind__in=(Resource.Kind.DATABASE, Resource.Kind.RUNTIME)
    )
    used = rows.filter(
        Q(kind=Resource.Kind.DATABASE, pk__in=links.values("target"))
        | Q(kind=Resource.Kind.RUNTIME, last_scan=scan)
    )
    again = any(
        None in were[row.pk] or were[row.pk] - whose(row) for row in used.filter(pk__in=were)
    )
    if since:
        for row in rows.exclude(pk__in=used.values("pk")).exclude(status__has_key="unused"):
            row.status = {**row.status, "unused": since, "visitors": list(whose(row))}
            row.save(update_fields=["status"])
    return again
