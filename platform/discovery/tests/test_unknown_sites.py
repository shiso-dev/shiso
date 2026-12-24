"""A site of the web proxy that leads to nothing SHISO knows may be anybody's. Whoever adopts
databases for their own clients sees a site only when it leads to an Odoo service of the server that
serves nobody else; administrators and people who discover servers see every site."""

import json
from typing import Any

import pytest

from base.accounts.models import RoleCapability
from base.tests.discovery_ingest_helpers import outputs
from discovery.models import Relation, Resource
from fleet.tests.agents_helpers import make_host

from .discovery_adoption_helpers import Ctx, res, scan
from .discovery_adoption_helpers import c as c
from .test_scoped_adoption import adopter
from .test_scoped_adoption_shared_server import exported, names_in

pytestmark = pytest.mark.django_db
SITE = "b.example.test"
API = "/api/v1/models/discovery"
KNOWN, UNKNOWN = "http://127.0.0.1:8069", "http://127.0.0.1:9000"
ELSEWHERE = "http://10.0.0.5:8069"  # the same port, on another server


def sites(*leads: str, name: str = SITE, odoo_port: str = "8069") -> dict[str, Any]:
    """The scan of the server, with one Nginx site that leads there."""
    data = json.loads(json.dumps(outputs("debian", "odoo_files-mirrored")))
    block = {"kind": "nginx", "server_names": [name], "proxy_pass": list(leads)}
    data["discover.edge"]["routes"]["items"].append(block)
    for config in data["discover.odoo_files"]["configs"]["items"]:
        if config["fields"].get("db_user") == "acme18":
            config["fields"]["http_port"] = odoo_port
    return dict(data)


def places(api: Any, name: str = SITE) -> set[str]:
    """Where this person meets the site."""
    route = res("route", name)
    found = set()
    for model in ("resource", "candidate"):
        if name in names_in(api, f"{API}.{model}/?page_size=100"):
            found.add(f"{model} list")
        if name in names_in(api, f"{API}.{model}/?search={name}"):
            found.add(f"{model} search")
        if api.get(f"{API}.{model}/{route.pk}").status_code == 200:
            found.add(f"{model} page")
        if name in exported(api, f"/api/v1/exports/discovery.{model.capitalize()}"):
            found.add(f"{model} export")
    relations = api.get(f"{API}.relation/?page_size=100")
    assert relations.status_code == 200, relations.content
    if route.pk in {row["source"] for row in relations.json()["results"]}:
        found.add("relation list")
    if name in api.get("/api/v1/attention?page_size=100").content.decode():
        found.add("attention")
    return found


EVERYWHERE = {"resource page"} | {
    f"{model} {place}"
    for model in ("resource", "candidate")
    for place in ("list", "search", "export")
}  # a candidate has no page of its own


@pytest.mark.parametrize("leads", [UNKNOWN, ELSEWHERE])
def test_a_site_that_leads_to_nothing_known_is_not_shown_to_an_adopter(c: Ctx, leads):
    api = adopter(c)
    scan(c.host, sites(leads))
    assert places(api) == set()
    assert EVERYWHERE <= places(c.admin_api)


def test_a_site_of_an_odoo_service_on_their_server_is_shown(c: Ctx):
    api = adopter(c)
    scan(c.host, sites(KNOWN))
    assert places(api) == EVERYWHERE | {"relation list"}


def test_a_site_that_led_to_that_service_once_is_not_shown(c: Ctx):
    api = adopter(c)
    scan(c.host, sites(KNOWN))
    for _ in range(2):
        scan(c.host, sites(UNKNOWN))
        assert places(api) == set()
    link = Relation.objects.get(source=res("route", SITE), kind="routes_to")
    assert link.basis == "earlier"  # it stays as history
    assert "relation list" in places(c.admin_api)
    scan(c.host, sites(KNOWN))
    link.refresh_from_db()
    assert link.basis == "proxy_port"
    assert EVERYWHERE <= places(api)


def test_a_site_that_is_gone_keeps_what_its_last_scan_knew(c: Ctx):
    api = adopter(c)
    scan(c.host, sites(KNOWN))
    known = Relation.objects.get(source=res("route", SITE), kind="routes_to")
    scan(c.host)
    assert res("route", SITE).state == "gone"
    known.refresh_from_db()
    assert known.basis == "proxy_port"
    assert "resource page" in places(api)
    scan(c.host, sites(UNKNOWN, name="c.example.test"))
    scan(c.host)
    assert places(api, "c.example.test") == set()


def test_an_older_link_of_a_site_that_is_gone_stays_history(c: Ctx):
    """An earlier version of SHISO did not mark it."""
    api = adopter(c)
    scan(c.host, sites(KNOWN))
    scan(c.host, sites(UNKNOWN))
    scan(c.host)
    Relation.objects.filter(source=res("route", SITE)).update(basis="proxy_port")
    scan(c.host)
    assert places(api) == set()


def test_a_site_of_a_service_that_serves_somebody_else_is_not_shown(c: Ctx):
    """The database is on another machine and was first found by another server, so nothing on this
    server says that client B uses it, except the service."""
    api = adopter(c)
    data = sites("http://127.0.0.1:8071")
    for config in data["discover.odoo_files"]["configs"]["items"]:
        if config["fields"].get("db_user") == "acme18":
            config["fields"] |= {"db_host": "db.remote", "http_port": "8071"}
        elif config["fields"].get("db_user") == "odoo19":
            config["fields"]["http_port"] = "8069"
    other = make_host("other")
    scan(other, data)
    remote = Resource.objects.get(kind="database", name="acme_prod", identity__contains="remote")
    Resource.objects.filter(pk=remote.pk).update(environment=c.env_b, state="adopted")
    scan(c.host, data)
    route = Resource.objects.get(kind="route", name=SITE, host=c.host)
    link = Relation.objects.get(source=route, kind="routes_to")
    assert (link.target.name, link.basis) == ("odoo18.service", "proxy_port")
    page = f"{API}.resource/{link.target_id}"
    assert api.get(page).status_code == 404
    assert api.get(f"{API}.resource/{route.pk}").status_code == 404
    assert api.get(f"{API}.candidate/{route.pk}").status_code == 404
    assert c.admin_api.get(f"{API}.resource/{route.pk}").status_code == 200


def test_whoever_discovers_servers_still_sees_every_site(c: Ctx):
    api = adopter(c)
    scan(c.host, sites(UNKNOWN))
    RoleCapability.objects.filter(role__key="developer", capability="discover_hosts").update(
        level="all"
    )
    assert EVERYWHERE <= places(api)
