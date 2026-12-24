"""Which Odoo a site of the web proxy belongs to, from what the agent sends to who may read the
proxy's log. The log holds the visitors of every site, so in doubt it is nobody's (None)."""

import json
from datetime import timedelta
from typing import Any

import pytest
from django.conf import settings
from django.utils import timezone
from jsonschema import Draft202012Validator

from base.tests.authority_helpers import world as world  # noqa: F401
from discovery.ingest import ingest
from discovery.models import DriftProposal, Relation, Resource, Scan
from fleet.agents import protocol
from fleet.agents.models import Host
from fleet.tests.agents_helpers import make_host, make_operation
from monitoring.logs import sources

pytestmark = pytest.mark.django_db
Data = dict[str, dict[str, Any]]
A = ["127.0.0.1:8069"]
TO_HOST: dict[str, Any] = {"redirects": ["$host"]}
REFUSES: dict[str, Any] = {"redirects": []}


@pytest.fixture
def host() -> Host:
    return make_host("proxy")


def items(*found: dict[str, Any], truncated: bool = False) -> dict[str, Any]:
    return {"count": len(found), "truncated": truncated, "items": list(found)}


def odoo(name: str, *options: str, config: str = "ok", **fields: Any) -> dict[str, Any]:
    """An Odoo service with one database of the same name; `options` are on its command line. It
    really listens where its configuration says."""
    ports = (("http_port", "xmlrpc_port", "8069"), ("gevent_port", "longpolling_port", "8072"))
    listens = [int(fields.get(new) or fields.get(old) or usual) for new, old, usual in ports]
    return {"name": name, "options": list(options), "config": config, "fields": fields,
            "listens": listens}  # fmt: skip


def site(name: str = "a.test", kind: str = "nginx", **block: Any) -> dict[str, Any]:
    return {"kind": kind, "server_names": [name], "proxy_pass": [], **block}


def labels(name: str, project: str, service: str = "odoo", **block: Any) -> dict[str, Any]:
    return site(name, "traefik", project=project, service=service, **block)


def container(project: str, service: str = "odoo", **more: Any) -> dict[str, Any]:
    known = {"value": "18.0", "source": "image_name"}
    return {
        "name": f"{project}-{service}-1", "image": "odoo:18.0", "state": "running",
        "project": project, "service": service, "odoo": {"version": known, "edition": known},
        "config": {"path_in_container": "/etc/odoo/odoo.conf", "path_on_host": f"/srv/{project}"},
        **more,
    }  # fmt: skip


OLD = object()  # an agent that does not say what it read


def found(
    *sites: dict[str, Any],
    odoos: tuple[dict[str, Any], ...] = (odoo("a", http_port="8069"),),
    containers: tuple[dict[str, Any], ...] = (),
    unread: Any = (),
    truncated: bool = False,
    docker: str = "ok",
    **probe: Any,
) -> Data:
    ok = {"status": "ok"}
    kinds = ("nginx", "caddy", "traefik")
    probes: dict[str, Any] = {kind: {**ok, **probe} for kind in kinds}
    probes |= {"certificates": ok, "cron": ok, "timers": ok}
    engine = (
        {"status": docker} if docker != "podman" else {"status": "unsupported", "detail": docker}
    )
    if docker != "ok":
        probes["traefik"] = engine
    said = [] if unread is OLD else [
        {"kind": kind, "server_names": [], "proxy_pass": [], "unread": list(unread)}
        for kind in kinds
    ]  # fmt: skip
    configs = [
        {"path": f"/etc/{o['name']}", "status": o["config"], "fields": o["fields"],
         "database_candidates": items(*[{"name": n} for n in o.get("databases", [o["name"]])])}
        for o in odoos
    ] + [
        {"path": f"/srv/{c['project']}", "status": "ok", "fields": {"db_host": "10.0.0.7"},
         "database_candidates": items({"name": c["project"]})}
        for c in containers if c["project"]
    ]  # fmt: skip
    units = [
        {"unit": f"{o['name']}.service", "status": "ok",
         "process_status": "ok",
         "process": {"config_path": f"/etc/{o['name']}", "option_names": o["options"]},
         **({} if unread is OLD or o["listens"] is None else {"listens": o["listens"]})}
        for o in odoos
    ]  # fmt: skip
    return {
        "discover.systemd": {"units": items(*units), "probes": {"units": ok}},
        "discover.compose": {"containers": items(*containers), "probes": {"docker": engine}},
        "discover.odoo_files": {"configs": items(*configs), "probes": {"configs": ok}},
        "discover.edge": {
            "routes": items(*sites, *said, truncated=truncated), "certificates": items(),
            "jobs": items(), "probes": probes,
        },
    }  # fmt: skip


def scan(host: Host, data: Data) -> Scan:
    return ingest(Scan.objects.create(operation=make_operation(), host=host), data)


def links(name: str = "a.test") -> list[tuple[str, str]]:
    """The Odoo a site leads to and how that is known, from the last scan that saw the site."""
    route = Resource.objects.get(kind="route", name=name)
    current = route.relations_out.filter(kind="routes_to", last_scan_id=route.last_scan_id)
    return [(r.target.name, r.basis) for r in current.select_related("target")]


def basis(host: Host, *sites: dict[str, Any], name: str = "a.test", **more: Any) -> Any:
    scan(host, found(*sites, **more))
    return links(name)


GOOD = [("a.service", "proxy_port")]
ELSEWHERE = [("a.service", "proxy_port_elsewhere")]


# ---------------------------------------------------------------------------------- who reads it
@pytest.fixture
def readers(host: Host, world: Any) -> Any:  # noqa: F811
    """Scan these sites, give each database its environment, and say who the log's visitors are."""
    environments = {"a": world.envs["A1-stg"], "b": world.envs["B1-stg"]}

    def read(*sites: dict[str, Any], **more: Any) -> set[str | None]:
        scan(host, found(*sites, **more))
        for name, environment in environments.items():
            Resource.objects.filter(kind="database", name=name).update(environment=environment)
        names = {e.pk: name for name, e in environments.items()}
        return {None if pk is None else names[pk] for pk in sources.proxy_users(host.pk)}

    return read


def test_odoos_own_nginx_example_leads_to_that_odoo_and_its_log_to_its_readers(host, readers):
    http = site("odoo.test", redirects=["$host"], listen=["80"])
    https = site(
        "odoo.test",
        proxy_pass=["http://odoochat", "http://odoo"],
        upstreams=["127.0.0.1:8072", "127.0.0.1:8069"],
    )
    a = odoo("a", workers="2")
    assert readers(http, https, site("_", **REFUSES), odoos=(a,), docker="unsupported") == {"a"}
    assert links("odoo.test") == GOOD


def test_an_agent_that_does_not_say_what_it_read_leaves_the_log_to_administrators(host, readers):
    old = site(proxy_pass=["http://127.0.0.1:8069"])
    assert readers(old, unread=OLD) == {"a", None}
    assert links() == GOOD  # as before
    old = site(proxy_pass=["http://127.0.0.1:8069", "http://127.0.0.1:9000"])
    assert basis(host, old, unread=OLD) == GOOD
    assert basis(host, site(proxy_pass=["http://127.example.test:8069"]), unread=OLD) == ELSEWHERE


@pytest.mark.parametrize(
    "part",
    [
        {"unread": ["/srv/x.conf"]},
        {"truncated": True},
        {"status": "denied"},
        {"status": "error"},
    ],
)
def test_a_configuration_read_in_part_leaves_the_log_to_administrators(readers, part):
    good = site(upstreams=A)
    assert readers(good) == {"a"}
    assert readers(good, **part) == {"a", None}


@pytest.mark.parametrize("task", ["systemd", "compose", "odoo_files", "edge"])
def test_a_scan_that_missed_something_leaves_the_log_to_administrators(host, readers, task):
    assert readers(site(upstreams=A)) == {"a"}
    data = found(site(upstreams=A))
    data[f"discover.{task}"]["probes"]["other"] = {"status": "denied"}
    scan(host, data)
    assert None in sources.proxy_users(host.pk)
    assert readers(site(upstreams=A)) == {"a"}  # and the next good scan opens it again


def test_a_server_without_docker_is_read_completely(host, readers):
    assert readers(site(upstreams=A), docker="unsupported") == {"a"}
    assert None in readers(site(upstreams=A), docker="podman")  # its containers are not seen
    shop = container("a")
    readers(site(upstreams=A), containers=(shop,))
    assert None in readers(site(upstreams=A), docker="unsupported")  # Docker did not answer


def test_only_the_last_finished_scan_counts(host, readers):
    def later(**scan_fields: Any) -> Scan:
        return Scan.objects.create(operation=make_operation(), host=host, **scan_fields)

    assert readers(site(upstreams=A)) == {"a"}
    running = later()
    assert None not in sources.proxy_users(host.pk)
    running.state, running.finished_at = "failed", timezone.now()
    running.save()
    assert None in sources.proxy_users(host.pk)
    assert readers(site(upstreams=A)) == {"a"}


def test_an_old_scan_says_nothing_about_today(host, readers):
    readers(site(upstreams=A))
    for minutes, unknown in ((44, False), (46, True)):  # three scans were due since
        Scan.objects.update(finished_at=timezone.now() - timedelta(minutes=minutes))
        assert (None in sources.proxy_users(host.pk)) is unknown


def test_no_finished_scan_means_unknown(host, readers):
    assert readers(site(upstreams=A)) == {"a"}
    Scan.objects.update(state="failed")
    assert None in sources.proxy_users(host.pk)


@pytest.mark.parametrize(
    ("other", "who"),
    [
        (site("b.test", upstreams=["127.0.0.1:9069"]), {"a", "b"}),
        (site("b.test", upstreams=["10.0.0.9:8069"]), {"a", "b", None}),  # another machine
        (site("b.test", upstreams=["127.0.0.1:9000"]), {"a", "b", None}),  # not an Odoo we know
        (site("b.test"), {"a", "b", None}),  # files of this server
        (site("b.test", **REFUSES), {"a", "b", None}),  # its visitors are in the log all the same
        (site("_", upstreams=["10.0.0.9:8069"]), {"a", "b", None}),
        (site("_", **TO_HOST), {"a", "b", None}),  # another program may serve those names
        (site("_", redirects=["a.test"]), {"a", "b"}),
        (site("_", **REFUSES), {"a", "b"}),
        (site("", **REFUSES), {"a", "b"}),
        (site(":80", "caddy", **REFUSES), {"a", "b"}),
    ],
)
def test_every_site_counts(readers, other, who):
    b = odoo("b", http_port="9069", gevent_port="9072")
    assert readers(site(upstreams=A), other, odoos=(odoo("a"), b)) == who


def test_all_blocks_without_a_name_must_be_harmless(readers):
    assert readers(site(upstreams=A), site("_", **REFUSES), site("_", **TO_HOST)) == {"a", None}


def test_an_odoo_without_a_site_counts_too(readers):
    b = odoo("b", http_port="9069")
    assert readers(site(upstreams=A), odoos=(odoo("a"), b)) == {"a", "b"}
    b = odoo("b", http_port="9069", config="denied")  # its databases are unknown
    assert readers(site(upstreams=A), odoos=(odoo("a"), b)) >= {"a", None}


B_TOO = (odoo("a", http_port="8069"), odoo("b", http_port="9069"))


def test_a_site_still_there_counts_however_old_the_last_scan_is(host, readers):
    readers(site(upstreams=A), site("b.test"))
    Resource.objects.update(last_seen=timezone.now() - timedelta(days=40))
    assert None in sources.proxy_users(host.pk)


@pytest.mark.parametrize(("db_host", "known"), [("db", False), ("10.0.0.7", True)])
def test_two_containers_that_name_the_same_database_host_and_database_are_unknown(
    host, readers, db_host, known
):
    """`db` is another server in each container, and both databases are one record: B's site must
    not count as A's because of it. An address is one server for both."""

    def plain(name: str, port: int) -> dict[str, Any]:
        ports = [{"ip": "0.0.0.0", "private": 8069, "public": port, "type": "tcp"}]
        config = {"path_in_container": "/etc/odoo/odoo.conf", "path_on_host": f"/srv/{name}"}
        return container("", "", name=name, ports=ports, config=config)

    both = (plain("a-odoo", 8069), plain("b-odoo", 8070))
    data = found(
        site(upstreams=A), site("b.test", upstreams=["127.0.0.1:8070"]), odoos=(), containers=both
    )
    data["discover.odoo_files"]["configs"] = items(*[
        {"path": f"/srv/{c['name']}", "status": "ok", "fields": {"db_host": db_host},
         "database_candidates": items({"name": "a"})} for c in both
    ])  # fmt: skip
    readers(site(upstreams=A))  # so that the database of A has its environment
    scan(host, data)
    environment = Resource.objects.get(kind="database", identity=f"pg@h{host.pk}:5432/a")
    Resource.objects.filter(kind="database").update(environment=environment.environment)
    assert links("b.test") == [("b-odoo", "proxy_port")]
    assert (None not in sources.proxy_users(host.pk)) is known


# ------------------------------------------------------------------------ where one site leads
@pytest.mark.parametrize(
    ("leads", "want"),
    [
        (["127.0.0.1:8069", "10.0.0.5:8069"], ELSEWHERE),
        (["127.0.0.1:8069", "127.0.0.1:9000"], ELSEWHERE),  # a part of the site is not Odoo's
        (["127.0.0.1:8069", "unknown"], ELSEWHERE),
        (["127.0.0.1:8069", "more"], ELSEWHERE),
        (["127.0.0.1:8069", "unix:"], ELSEWHERE),
        (["127.example.test:8069"], ELSEWHERE),
        (["127.0.0.1:8069$x"], []),
        (["$b"], []),
        (["odoo"], []),
        (["localhost:8069", "127.0.0.1:8069"], GOOD),
        (["127.0.0.2:8069"], ELSEWHERE),  # another program may listen there
        (["[::1]:8069"], ELSEWHERE),
    ],
)
def test_all_of_a_site_must_lead_to_that_odoo(host, leads, want):
    assert basis(host, site(upstreams=leads)) == want


@pytest.mark.parametrize(
    ("kind", "names", "certain"),
    [
        ("nginx", ["a.test"], True),
        ("nginx", ["a.test", "www.a.test"], True),
        ("caddy", ["http://A.test", "a.test:8443"], True),
        ("nginx", ["_"], False),
        ("nginx", [""], False),
        ("nginx", ["*.a.test"], False),
        ("nginx", [".a.test"], False),
        ("nginx", ["~^(?<c>[a-z]{2,9})\\.test$"], False),
        ("nginx", ["$hostname"], False),
        ("nginx", ["a.test", "*.b.test"], False),
        ("nginx", ["a.test", "_"], False),
        ("caddy", [":80"], False),
        ("caddy", ["http://"], False),
        ("caddy", ["https://*.a.test"], False),
        ("caddy", ["{$SITE}"], False),
        ("traefik", ["a.test"], True),
        ("traefik", ["_"], False),
        ("traefik", ["a.test", "_"], False),
    ],
)
def test_every_name_of_a_site_must_be_certain(readers, kind, names, certain):
    """A block for any name, or for a pattern, answers for sites nobody can list."""
    leads = {"project": "a", "service": "odoo"} if kind == "traefik" else {"upstreams": A}
    block = {**site(kind=kind, **leads), "server_names": names}
    more = {"odoos": (), "containers": (container("a"),)} if kind == "traefik" else {}
    assert readers(block, **more) == ({"a"} if certain else {"a", None})


def test_every_block_of_the_name_counts(host):
    assert basis(host, site(upstreams=A), site(upstreams=["10.0.0.5:80"])) == ELSEWHERE
    assert basis(host, site(upstreams=A), site()) == ELSEWHERE
    assert basis(host, site(upstreams=A), site(**TO_HOST), site(**REFUSES)) == GOOD


def test_the_second_port_must_be_the_odoos_own(host):
    both = site(upstreams=["127.0.0.1:8069", "127.0.0.1:8072"])
    a = odoo("a", http_port="8069", workers="2")
    b = odoo("b", http_port="9069", workers="2")
    assert basis(host, both, odoos=(a,)) == GOOD  # it sets no other
    assert basis(host, both, odoos=(a, b)) == ELSEWHERE  # both may have it
    b["fields"]["gevent_port"] = "8072"
    assert basis(host, both, odoos=(a, b)) != GOOD  # it is the other's
    b["fields"]["gevent_port"] = "9072"
    assert basis(host, both, odoos=(a, b)) == GOOD
    for key in ("gevent_port", "longpolling_port"):
        other = odoo("a", http_port="8069", workers="2", **{key: "8073"})
        assert basis(host, both, odoos=(other,)) == ELSEWHERE


def test_odoo_listens_on_the_second_port_only_with_workers(host):
    both = site(upstreams=["127.0.0.1:8069", "127.0.0.1:8072"])
    alone = site(upstreams=["127.0.0.1:8072"])
    for workers, want in (("2", GOOD), ("0", ELSEWHERE), ("", ELSEWHERE), ("two", ELSEWHERE)):
        a = odoo("a", workers=workers)
        assert basis(host, both, odoos=(a,)) == want, workers
        assert basis(host, alone, odoos=(a,)) == [], workers  # it links nothing alone
    assert basis(host, both, odoos=(odoo("a"),)) == ELSEWHERE
    assert basis(host, both, odoos=(odoo("a", "workers", workers="2"),)) == ELSEWHERE
    chat = [{"ip": "0.0.0.0", "private": 8072, "public": 18072, "type": "tcp"}]
    shop = container("shop", ports=chat)  # what a container publishes is its own
    leads = site(upstreams=["127.0.0.1:18072"])
    assert basis(host, leads, odoos=(), containers=(shop,)) == [("shop/odoo", "proxy_port")]


def test_a_port_that_two_odoos_set_leads_to_neither(host):
    a, b = odoo("a", http_port="8070"), odoo("b", http_port="8070")
    assert basis(host, site(upstreams=["127.0.0.1:8070"]), odoos=(a, b)) == []
    route = Resource.objects.get(kind="route")
    assert route.status["ambiguous_runtimes"] == ["a.service", "b.service"]


def test_the_usual_port_is_not_ones_own_when_nobody_can_tell(host):
    usual = site(upstreams=A)
    assert basis(host, usual, odoos=(odoo("a"),)) == GOOD
    assert basis(host, usual, odoos=(odoo("a", xmlrpc_port="8071"),)) == []
    assert basis(host, usual, odoos=(odoo("a", "http-port"),)) == []  # the command line wins
    assert basis(host, usual, odoos=(odoo("a", "p", http_port="8069"),)) == ELSEWHERE
    assert basis(host, usual, odoos=(odoo("a"), odoo("b"))) == []
    assert basis(host, usual, odoos=(odoo("a"), odoo("b", config="denied"))) == []


def test_a_published_port_of_a_container_is_its_own_when_loopback_reaches_it(host):
    for ip, want in (("0.0.0.0", "proxy_port"), ("127.0.0.1", "proxy_port"), ("10.0.0.5", None)):
        ports = [{"ip": ip, "private": 8069, "public": 18069, "type": "tcp"}]
        one = container("shop", ports=ports)
        got = basis(host, site(upstreams=["127.0.0.1:18069"]), odoos=(), containers=(one,))
        assert got in ([("shop/odoo", want)], [("shop/odoo", "proxy_port_elsewhere")])
        assert (got[0][1] == "proxy_port") is (want == "proxy_port")


def test_a_new_port_setting_is_no_drift_on_an_adopted_odoo(host):
    scan(host, found(site(upstreams=A)))
    Resource.objects.update(state="adopted")
    scan(host, found(site(upstreams=A, redirects=[]), odoos=(odoo("a", http_port="8069", gevent_port="8072", workers="2"),)))  # fmt: skip # noqa: E501
    assert not DriftProposal.objects.exists()


# ---------------------------------------------------------------------------------- redirects
@pytest.mark.parametrize(
    "to", ["a.test", "A.Test", "a.test."]
)  # the default port is dropped by the agent
def test_a_site_that_only_redirects_belongs_to_the_odoo_of_the_other(host, readers, to):
    other = site("www.test", redirects=[to])
    assert readers(other, site(upstreams=A)) == {"a"}
    assert links("www.test") == [("a.service", "redirect")]


def test_a_redirect_that_leads_to_no_linked_site_here_is_not_linked(host):
    def www(*sites: dict[str, Any], to: str = "a.test", **block: Any) -> Any:
        return basis(host, site("www.test", redirects=[to], **block), *sites, name="www.test")

    a = site(upstreams=A)
    assert www(a) == [("a.service", "redirect")]
    assert www(a, to="other.test") == []
    assert www(a, to="a.test:8443") == []
    assert www(a, to="_") == []
    assert www(a, to="$host") == []
    assert www(site(upstreams=["10.0.0.5:8069"])) == []
    assert www(a, site(upstreams=["10.0.0.5:8069"])) == []
    assert www(a, site("A.TEST", upstreams=["10.0.0.5:8069"])) == []  # the same name
    assert www(site(redirects=["c.test"]), site("c.test", upstreams=A)) == []  # a chain
    assert www(site(redirects=["www.test"])) == []  # a loop
    assert www(a, to="www.test") == []  # itself
    assert www(site(kind="caddy", upstreams=A)) == []  # the site of another proxy
    assert www(a, site("www.test", upstreams=["127.0.0.1:9000"])) == []  # it serves something too
    assert www(a, site("www.test", redirects=["other.test"])) == []
    assert www(a, site("www.test", upstreams=A)) == GOOD


def test_an_http_and_an_https_site_of_caddy_are_one_name(host):
    http, https = site("http://a.test", "caddy", **TO_HOST), site("a.test", "caddy", upstreams=A)
    assert basis(host, http, https, name="http://a.test") == [("a.service", "redirect")]
    other = site("https://a.test:443", "caddy", upstreams=["10.0.0.5:80"])
    assert basis(host, http, https, other, name="http://a.test") == []


# ------------------------------------------------------------------------------------ Traefik
SHOP = [("shop/odoo", "traefik_labels")]


def test_a_traefik_site_belongs_to_the_odoo_of_its_container(host):
    one, two = container("shop"), container("erp")

    def shop(*sites: dict[str, Any], name: str = "a.test") -> Any:
        return basis(host, *sites, name=name, odoos=(), containers=(one, two))

    a = labels("a.test", "shop")
    assert shop(a) == SHOP
    assert shop(labels("a.test", "shop", upstreams=["other@docker"])) != SHOP
    assert shop(a, labels("a.test", "erp")) == []
    assert shop(a, labels("a.test", "shop", "whoami")) != SHOP
    assert shop(a, labels("a.test", "certbot", "certbot", redirects=[])) == SHOP
    assert shop(a, labels("w.test", "shop", redirects=["a.test"]), name="w.test") == [
        ("shop/odoo", "redirect")
    ]


@pytest.mark.parametrize(
    ("listens", "main", "both"),
    [
        ([8069, 8072], GOOD, GOOD),
        ([8069], GOOD, ELSEWHERE),  # another program may have the second port
        ([8072], [], []),  # and here the main one
        ([], [], []),
        (None, [], []),  # an agent that does not say so
    ],
)
@pytest.mark.parametrize("own", [{"http_port": "8069", "gevent_port": "8072"}, {}])
def test_a_port_counts_when_the_service_really_listens_there(host, listens, main, both, own):
    a = {**odoo("a", workers="2", **own), "listens": listens}
    assert basis(host, site(upstreams=A), odoos=(a,)) == (main or ANYWHERE[bool(own)])
    leads = site(upstreams=["127.0.0.1:8069", "127.0.0.1:8072"])
    assert basis(host, leads, odoos=(a,)) == (both or ANYWHERE[bool(own)])


ANYWHERE = {True: ELSEWHERE, False: []}  # what the configuration says is still shown


def test_another_programs_port_leaves_the_log_to_administrators(readers):
    assert readers(site(upstreams=A)) == {"a"}
    other = {**odoo("a", http_port="8069"), "listens": [8070]}  # changed and not restarted
    assert readers(site(upstreams=A), odoos=(other,)) == {"a", None}


def test_an_old_agent_is_named_as_the_reason_where_there_is_a_proxy(host):
    a = odoo("a", http_port="8069")
    scan(host, found(site(upstreams=A)))
    assert not sources.agent_too_old(host.pk)
    scan(host, found(site(upstreams=A), unread=OLD))
    assert sources.agent_too_old(host.pk)
    scan(host, found(site(upstreams=A), odoos=({**a, "listens": None},)))
    assert sources.agent_too_old(host.pk)
    unreadable = found(site(upstreams=A), odoos=({**a, "listens": None},))
    unreadable["discover.systemd"]["probes"]["cmdline"] = {"status": "error"}
    scan(host, unreadable)
    assert not sources.agent_too_old(host.pk)  # an update would not help
    Resource.objects.filter(kind="route").update(state="gone")
    scan(host, found(unread=OLD))
    assert not sources.agent_too_old(host.pk)


ACME = {"image": "acme/odoo:1"}
ELSE = {"path_in_container": "/etc/odoo/odoo.conf", "path_on_host": "/srv/c"}
WORDPRESS = {"image": "wordpress:6", "odoo": None, "config": None}


@pytest.mark.parametrize("first", [True, False])
@pytest.mark.parametrize(
    ("second", "alike"),
    [
        ({}, True),
        ({"mounts": [{"type": "volume", "source": "x", "destination": "/var/lib/odoo"}]}, True),
        ({"state": "exited"}, True),
        (ACME, False),
        ({**ACME, "state": "exited"}, False),
        ({"config": ELSE}, False),
        ({"config": None}, False),
        (WORDPRESS, False),
    ],
)
def test_two_containers_with_the_names_of_one_service_must_be_alike(
    host, readers, second, alike, first
):
    """The names are labels, and an image can bring them itself: when the two differ, nobody can
    tell whose Odoo this is, for the proxy's log, for its own, and for whatever asks next."""
    a = labels("a.test", "a")
    pair = (container("a"), container("a", name="a-odoo-2", **second))
    more: dict[str, Any] = {"odoos": (), "containers": pair if first else pair[::-1]}
    assert readers(a, odoos=(), containers=(container("a"),)) == {"a"}
    Resource.objects.update(state="adopted")
    assert readers(a, **more) == ({"a"} if alike else {"a", None})
    assert links() == ([("a/odoo", "traefik_labels")] if alike else [])
    runtime = Resource.objects.get(kind="runtime")
    assert (None in runtime.certain_environments()) is not alike
    own = [
        s for s in sources.for_subject(host.pk, runtime_environment(), lambda who: None not in who)
        if s.kind == "container"
    ]  # fmt: skip
    assert own == []  # also of two that are alike: the first one's log is not the service's
    assert readers(a, odoos=(), containers=(container("a"),)) == {"a"}  # and it is over


def runtime_environment() -> int:
    pk = Resource.objects.get(kind="database", name="a").environment_id
    assert pk is not None
    return pk


def test_a_port_of_a_container_that_is_not_like_its_twin_leads_nowhere(host):
    ports = [{"ip": "0.0.0.0", "private": 8069, "public": 18069, "type": "tcp"}]
    one, two = container("a", ports=ports), container("a", name="x", **ACME)
    to = site(upstreams=["127.0.0.1:18069"])
    more: dict[str, Any] = {"odoos": ()}
    assert basis(host, to, containers=(one,), **more) == [("a/odoo", "proxy_port")]
    assert basis(host, to, containers=(one, two), **more) == []
    assert basis(host, to, containers=(one, two), unread=OLD, **more) == []


LISTS = [
    ("systemd", "units", "systemd.units"),
    ("compose", "containers", "compose.docker"),
    ("odoo_files", "configs", "odoo_files.configs"),
]


@pytest.mark.parametrize(("task", "key", "probe"), LISTS)
def test_a_cut_list_makes_the_scan_partial_and_nothing_gone(host, readers, task, key, probe):
    good: dict[str, Any] = {"containers": (container("shop"), container("b"))}
    readers(site(upstreams=A), odoos=B_TOO, **good)
    count = Resource.objects.exclude(state="gone").count()
    data = found(site(upstreams=A), odoos=B_TOO, **good)
    data[f"discover.{task}"][key]["truncated"] = True
    data[f"discover.{task}"][key]["items"].pop()
    done = scan(host, data)
    assert done.probes[probe] == {"status": "error", "detail": "truncated"}
    assert done.partial
    assert None in sources.proxy_users(host.pk)
    assert Resource.objects.exclude(state="gone").count() == count


@pytest.mark.parametrize("key", ["database_candidates", "filestores"])
def test_an_odoo_with_more_databases_than_the_scan_lists_makes_it_partial(host, readers, key):
    assert readers(site(upstreams=A)) == {"a"}
    data = found(site(upstreams=A))
    config = data["discover.odoo_files"]["configs"]["items"][0]
    config[key] = {**items({"name": "a", "path": "/x", "database": "a"}), "truncated": True}
    assert scan(host, data).partial
    assert None in sources.proxy_users(host.pk)


def test_a_cut_list_of_all_services_makes_the_scan_partial(host, readers):
    data = found(site(upstreams=A))
    data["discover.systemd"]["services_truncated"] = True
    assert scan(host, data).partial


def test_plain_containers_are_two_odoos_and_get_no_site(host):
    one, two = container("", "", name="one"), container("", "", name="two")
    assert basis(host, labels("a.test", "", ""), odoos=(), containers=(one, two)) == []
    runtimes = Resource.objects.filter(kind="runtime")
    assert sorted(r.name for r in runtimes) == ["one", "two"]
    assert {r.identity for r in runtimes} == {f"h{host.pk}:container:{n}" for n in ("one", "two")}
    assert basis(host, labels("a.test", "", ""), odoos=(), containers=(one,), unread=OLD) == []


def test_a_site_that_led_to_an_odoo_and_does_not_now_is_unknown(host, readers):
    assert readers(site(upstreams=A)) == {"a"}
    assert readers(site(upstreams=["10.0.0.5:80"])) == {"a", None}
    assert Relation.objects.filter(kind="routes_to").exists()  # the old link stays as history


# ------------------------------------------------------------------------- an older platform
def test_an_older_platform_takes_the_scan_of_a_new_agent():
    """It refuses a whole scan for one field it does not know in `probes`, so every new field
    stands in a list whose entries may have more fields."""
    new = found(site(upstreams=A), site("b.test", redirects=[]), unread=["/srv/x"])
    edge = new["discover.edge"]
    assert protocol.schema_problem("discover-edge-output.json", edge) is None
    schemas = settings.BASE_DIR.parent / "docs" / "protocol" / "schemas"
    older = json.loads((schemas / "discover-edge-output.json").read_text("utf-8"))
    route = older["properties"]["routes"]["properties"]["items"]["items"]["properties"]
    for field in ("upstreams", "redirects", "unread"):
        del route[field]
    assert list(Draft202012Validator(older).iter_errors(edge)) == []
    edge["probes"]["nginx"]["unread"] = []
    assert protocol.schema_problem("discover-edge-output.json", edge) is not None

    ok = {"status": "ok"}
    systemd = new["discover.systemd"] | {"services_known": 1, "services_truncated": False}
    systemd["probes"] = {"units": ok, "cmdline": ok}
    systemd["units"]["items"][0]["process"]["interpreter_verified"] = False
    assert systemd["units"]["items"][0]["listens"]
    assert protocol.schema_problem("discover-systemd-output.json", systemd) is None
    older = json.loads((schemas / "discover-systemd-output.json").read_text("utf-8"))
    del older["properties"]["units"]["properties"]["items"]["items"]["properties"]["listens"]
    assert list(Draft202012Validator(older).iter_errors(systemd)) == []
