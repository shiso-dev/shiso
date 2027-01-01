"""C3: what ingestion makes of the four discover.* outputs, on outputs recorded from the real agent
against the stub fixtures F1-F6 (`tests/data/discovery`, stub mode; a host-driven re-run is
`scripts/acceptance/c3_scan.sh`). No agent, worker or Temporal here: `ingest` is a function of the
database and four JSON documents."""

import copy
import json
from typing import Any

import pytest

from base.tenancy.models import Client, Environment, Project
from base.tests.discovery_ingest_helpers import outputs
from discovery.ingest import ingest
from discovery.models import DriftProposal, Relation, Resource, Scan
from fleet.agents.models import Host
from fleet.tests.agents_helpers import make_host, make_operation

pytestmark = pytest.mark.django_db
PLANTED = "planted-value-that-must-not-be-stored"


def scan(host: Host, data: dict[str, dict[str, Any]]) -> Scan:
    return ingest(Scan.objects.create(operation=make_operation(), host=host), data)


def res(kind: str, name: str) -> Resource:
    return Resource.objects.get(kind=kind, name=name)


def related(source: Resource, kind: str) -> list[str]:
    qs = Relation.objects.filter(source=source, kind=kind).select_related("target")
    return sorted(r.target.name for r in qs)


@pytest.fixture
def debian() -> Host:
    return make_host("debian")


@pytest.fixture
def first(debian: Host) -> Scan:
    return scan(debian, outputs("debian", "odoo_files-mirrored"))


def test_f1_a_custom_path_runtime_with_version_edition_duplicates_and_one_unverified_database(
    first: Scan, debian: Host
):
    rt = res("runtime", "odoo18.service")
    assert rt.identity == f"h{debian.pk}:systemd:odoo18.service" and rt.state == "candidate"
    a = rt.attributes
    assert a["config_path"] == "/opt/acme/odoo.conf"
    assert a["version"] == {
        "value": "18.0", "source": "release_py", "evidence": "/opt/acme/odoo/odoo/release.py"
    }  # fmt: skip
    assert (a["edition"]["value"], a["edition"]["source"]) == ("enterprise", "addon_paths")
    assert a["addons_path"] == ["/opt/acme/enterprise", "/opt/acme/odoo/odoo/addons",
                                "/opt/acme/custom"]  # fmt: skip
    assert [d["module"] for d in a["duplicates"]] == ["account_accountant"]
    assert a["duplicates"][0]["shadowed"] == ["/opt/acme/custom"]
    assert a["secret_keys"] == ["admin_passwd", "db_password"]  # names only
    assert a["interpreter"] == {"argv0": "/bin/sh", "verified": False}
    assert rt.status["active_state"] == "active" and "discover.systemd" in rt.evidence
    db = res("database", "acme_prod")
    assert db.attributes["label"] == "unverified" and db.attributes["verified"] is False
    assert db.identity == f"pg@h{debian.pk}:5432/acme_prod"
    assert related(rt, "serves") == ["acme_prod"]
    fs = res("filestore", "/var/lib/odoo18/filestore/acme_prod")
    assert related(db, "stored_in") == [fs.name]


def test_f2_one_runtime_serves_three_databases_and_its_sharing_is_unknown_until_assigned(
    first: Scan,
):
    rt = res("runtime", "odoo19.service")
    assert rt.derived["databases"] == ["acme_main", "acme_staging", "beta_prod"]
    assert rt.derived["affected_scope"] == rt.derived["databases"]
    assert rt.derived["multi_database"] is True and rt.derived["databases_label"] == "unverified"
    assert rt.derived["shared"] == "unknown"  # a database name says nothing about its client
    assert rt.attributes["dbfilter"] == "^(acme_.*|beta_.*)$"
    assert rt.attributes["command_secret_options"] == ["db_password"]


def assign(db_name: str, client: Client) -> None:
    project = Project.objects.create(client=client, name=f"p-{db_name}")
    env = Environment.objects.create(project=project, client=client, name=db_name, kind="staging")
    Resource.objects.filter(kind="database", name=db_name).update(environment=env)


def test_f2_the_runtime_needs_separation_once_databases_of_two_environments_are_assigned(
    first: Scan, debian: Host
):
    acme, beta = (
        Client.objects.create(name="Acme", slug="acme"),
        Client.objects.create(name="Beta", slug="beta"),
    )
    assign("acme_main", acme)
    scan(debian, outputs("debian", "odoo_files-mirrored"))
    rt = res("runtime", "odoo19.service")
    assert rt.derived["shared"] == "unknown" and rt.derived["isolation"] == "unknown"
    assign("acme_staging", acme)  # a second environment (of the same client), one still loose
    scan(debian, outputs("debian", "odoo_files-mirrored"))
    rt = res("runtime", "odoo19.service")
    assert rt.derived["shared"] is True and rt.derived["isolation"] == "needs_separation"
    assert rt.derived["clients"] == [acme.pk]  # the old per-client rule said "not shared" here
    assign("beta_prod", beta)
    scan(debian, outputs("debian", "odoo_files-mirrored"))
    rt = res("runtime", "odoo19.service")
    assert rt.derived["shared"] is True and rt.derived["clients"] == sorted([acme.pk, beta.pk])
    assert len(rt.derived["members"]) == 3


def test_f3_a_compose_runtime_takes_version_and_edition_from_the_image_name(first: Scan):
    rt = res("runtime", "shop/odoo")
    assert rt.identity.endswith(":compose:shop/odoo") and "container" not in rt.identity
    assert rt.attributes["version"] == {"value": "18", "source": "image_name"}
    assert rt.attributes["edition"] == {"value": "enterprise", "source": "image_name"}
    assert rt.attributes["env_odoo_version"] == {"value": "19.0", "use": "evidence only"}
    assert rt.attributes["db_host"] == "db" and rt.attributes["db_name"] == "shop"
    assert rt.attributes["env_secret_keys"] == ["DB_PASSWORD"]
    server = res("postgres_server", f"h{rt.host_id}/shop/db:5432")
    assert related(rt, "uses_server") == [server.name]
    route = res("route", "shop.example.test")
    assert route.flavor == "traefik" and route.attributes["rule"] == "Host(`shop.example.test`)"
    assert related(route, "routes_to") == ["shop/odoo"]
    assert Relation.objects.get(source=route, kind="routes_to").basis == "traefik_labels"


def test_f4_two_runtimes_on_one_host_share_a_postgresql_server_and_a_version_can_be_unknown(
    first: Scan,
):
    e19 = res("runtime", "erp19/odoo")
    assert e19.attributes["version"]["value"] == "19"
    assert e19.attributes["edition"] == {"value": "unknown", "source": ""}
    server = res("postgres_server", f"h{e19.host_id}/erp18/db:5432")
    # two runtimes use it, but no database is assigned yet: its members are not known (V1P10)
    assert server.derived == {
        "shared_by": ["erp18/odoo", "erp19/odoo"],
        "members": [],
        "isolation": "unknown",
        "shared": "unknown",
    }
    assert Relation.objects.get(source=e19, kind="uses_server").basis == "shared_network"


def test_f5_a_missing_permission_leaves_a_partial_inventory_with_a_route_and_a_certificate():
    ubuntu = make_host("ubuntu")
    s = scan(ubuntu, outputs("ubuntu"))
    rt = res("runtime", "odoo-shop.service")
    assert rt.attributes["version"]["value"] == "unknown"
    assert rt.attributes["config_status"] == "denied"  # the configuration was never readable
    assert rt.attributes["missing_permissions"] == ["/opt/shop/*.conf"]  # and the pattern to add
    route = res("route", "shop.example.test")
    assert route.attributes["proxy_pass"] == ["http://127.0.0.1:8069"]
    (cert,) = route.status["certificates"]  # D7
    assert cert["subject"] == "CN=shop.example.test" and cert["not_after"].startswith("2046-")
    assert s.partial and s.state == "succeeded"
    assert s.probes["compose.docker"]["status"] == "unsupported"  # F6: no Docker socket
    assert s.probes["systemd.units"]["status"] == "ok"  # and the other probes still answered


def test_a_second_scan_creates_no_resource_and_a_recreated_container_keeps_its_identity(
    first: Scan, debian: Host
):
    before = set(Resource.objects.values_list("id", "identity"))
    relations = Relation.objects.count()
    again = outputs("debian", "odoo_files-mirrored")
    for c in again["discover.compose"]["containers"]["items"]:
        c["name"] = c["name"] + "-recreated"  # a new container: new name, same project/service
    second = scan(debian, again)
    assert set(Resource.objects.values_list("id", "identity")) == before
    assert Relation.objects.count() == relations
    rt = res("runtime", "shop/odoo")
    assert rt.last_scan_id == second.pk and rt.first_scan_id == first.pk
    assert rt.status["container"] == "shop-odoo-1-recreated"
    assert DriftProposal.objects.count() == 0 and rt.last_seen > rt.first_seen


def test_a_changed_attribute_on_an_adopted_resource_is_a_proposal_and_changes_nothing(
    first: Scan, debian: Host
):
    rt = res("runtime", "odoo18.service")
    Resource.objects.filter(pk=rt.pk).update(state="adopted")
    changed = outputs("debian", "odoo_files-mirrored")
    cfg = next(c for c in changed["discover.odoo_files"]["configs"]["items"]
               if c["path"] == "/opt/acme/odoo.conf")  # fmt: skip
    cfg["fields"]["http_port"] = "8070"
    unit = next(
        u for u in changed["discover.systemd"]["units"]["items"] if u["unit"] == "odoo18.service"
    )
    unit["active_state"] = "failed"
    second = scan(debian, changed)
    rt.refresh_from_db()
    assert rt.attributes["http_port"] == "8069" and rt.state == "adopted"  # never overwritten
    assert rt.status["active_state"] == "failed" and rt.last_scan_id == second.pk
    (proposal,) = DriftProposal.objects.filter(resource=rt)
    assert proposal.changes == {"http_port": {"from": "8069", "to": "8070"}}
    assert proposal.state == "open" and proposal.scan_id == second.pk
    scan(debian, changed)  # the same change again is not proposed twice
    assert DriftProposal.objects.filter(resource=rt).count() == 1


def test_a_candidate_takes_the_new_values_and_a_vanished_one_is_gone_only_if_the_probe_was_ok(
    first: Scan, debian: Host
):
    gone = outputs("debian", "odoo_files-mirrored")
    gone["discover.systemd"]["units"]["items"] = [
        u for u in gone["discover.systemd"]["units"]["items"] if u["unit"] != "odoo18.service"
    ]
    broken = copy.deepcopy(gone)
    broken["discover.systemd"]["probes"]["units"] = {
        "status": "error",
        "detail": "helper_unreachable",
    }
    scan(debian, broken)
    assert res("runtime", "odoo18.service").state == "candidate"  # a failed probe proves nothing
    scan(debian, gone)
    assert res("runtime", "odoo18.service").state == "gone"
    scan(debian, outputs("debian", "odoo_files-mirrored"))
    assert res("runtime", "odoo18.service").state == "candidate"  # seen again


def test_an_adopted_resource_that_disappears_gets_a_proposal_not_a_state_change(
    first: Scan, debian: Host
):
    rt = res("runtime", "odoo18.service")
    Resource.objects.filter(pk=rt.pk).update(state="adopted")
    gone = outputs("debian", "odoo_files-mirrored")
    units = gone["discover.systemd"]["units"]
    units["items"] = [u for u in units["items"] if u["unit"] != "odoo18.service"]
    scan(debian, gone)
    rt.refresh_from_db()
    assert rt.state == "adopted"
    assert DriftProposal.objects.get(resource=rt).changes == {
        "present": {"from": True, "to": False}
    }


def test_one_that_is_found_again_needs_no_answer_and_is_noticed_when_it_goes_again(
    first: Scan, debian: Host
):
    rt = res("runtime", "odoo18.service")
    Resource.objects.filter(pk=rt.pk).update(state="adopted")
    gone = outputs("debian", "odoo_files-mirrored")
    units = gone["discover.systemd"]["units"]
    units["items"] = [u for u in units["items"] if u["unit"] != "odoo18.service"]
    for data, open_ones in ((gone, 1), (outputs("debian", "odoo_files-mirrored"), 0), (gone, 1)):
        scan(debian, copy.deepcopy(data))
        assert DriftProposal.objects.filter(resource=rt).count() == open_ones


def test_a_value_outside_the_field_allow_list_is_never_stored(debian: Host):
    data = outputs("debian", "odoo_files-mirrored")
    cfg = data["discover.odoo_files"]["configs"]["items"][0]
    cfg["fields"]["admin_passwd"] = PLANTED  # an agent bug must not reach the database
    data["discover.systemd"]["units"]["items"][0]["process"]["note"] = PLANTED
    scan(debian, data)
    dump = json.dumps(
        [list(m.objects.values()) for m in (Resource, Relation, DriftProposal, Scan)], default=str
    )
    assert PLANTED not in dump and "admin_passwd" in dump  # only as a name, as {"present"}


def block(listen: str, certs: tuple[str, ...] = (), proxy: tuple[str, ...] = ()) -> dict[str, Any]:
    return {
        "kind": "nginx", "server_names": ["two.example.test"], "listen": [listen],
        "ssl_certificate": list(certs), "proxy_pass": list(proxy),
    }  # fmt: skip


PLAIN = block("80")
RSA, ECDSA = "/etc/letsencrypt/live/two/fullchain.pem", "/etc/letsencrypt/live/two/ecdsa.pem"


def with_edge(*blocks: dict[str, Any], truncated: bool = False) -> dict[str, dict[str, Any]]:
    """The recorded debian outputs with these Nginx blocks and one agent result for `RSA`."""
    data = outputs("debian", "odoo_files-mirrored")
    cert = {
        "referenced_by_nginx": RSA, "path": "/etc/letsencrypt/live/two/cert.pem", "status": "ok",
        "subject": "CN=two.example.test", "not_after": "2046-01-01T00:00:00Z",
    }  # fmt: skip
    data["discover.edge"] = {
        "routes": {"items": list(blocks), "truncated": truncated},
        "certificates": {"items": [cert], "truncated": False},
        "probes": {"nginx": {"status": "ok"}},
    }
    return data


def stored_certificates() -> list[tuple[str, str]]:
    route = res("route", "two.example.test")
    return [(c["referenced"], c["status"]) for c in route.status.get("certificates", [])]


def test_d1_the_certificate_of_a_later_block_of_the_name_is_stored(debian: Host):
    scan(debian, with_edge(PLAIN, block("443 ssl", (RSA,))))
    assert stored_certificates() == [(RSA, "ok")]
    route = res("route", "two.example.test")
    assert route.status["certificates"][0]["not_after"].startswith("2046-")
    assert route.attributes["listen"] == ["80"]  # the attributes stay the first block's


def test_d2_every_certificate_of_the_name_is_stored_once(debian: Host):
    scan(debian, with_edge(block("443 ssl", (RSA, ECDSA)), block("8443 ssl", (RSA,))))
    assert [path for path, _ in stored_certificates()] == [RSA, ECDSA]


def test_d3_a_path_the_agent_sent_no_result_for_is_unread(debian: Host):
    scan(debian, with_edge(block("443 ssl", (ECDSA,))))
    assert stored_certificates() == [(ECDSA, "unread")]


def test_d4_a_certificate_found_in_a_later_block_is_no_drift_on_an_adopted_route(debian: Host):
    scan(debian, with_edge(PLAIN))
    Resource.objects.filter(kind="route", name="two.example.test").update(state="adopted")
    scan(debian, with_edge(PLAIN, block("443 ssl", (RSA,), ("http://127.0.0.1:8069",))))
    assert stored_certificates() == [(RSA, "ok")]
    assert not DriftProposal.objects.filter(resource__name="two.example.test").exists()


def test_d5_the_proxy_port_of_a_later_block_relates_the_route_to_its_runtime(debian: Host):
    scan(debian, with_edge(PLAIN, block("443 ssl", (RSA,), ("http://127.0.0.1:8069",))))
    assert related(res("route", "two.example.test"), "routes_to") == ["odoo18.service"]


@pytest.mark.parametrize(
    ("upstreams", "basis"),
    [
        (("http://127.0.0.1:8069", "http://127.0.0.1:8072"), "proxy_port"),
        (("http://localhost:8069",), "proxy_port"),
        (("http://[::1]:8069",), "proxy_port"),
        (("http://10.0.0.5:8069",), "proxy_port_elsewhere"),  # the port alone fits
        (("http://127.0.0.1:8069", "http://10.0.0.5:9000"), "proxy_port_elsewhere"),
        (("http://127.0.0.1:8069", "http://backend"), "proxy_port_elsewhere"),
    ],
)
def test_d5_a_route_that_may_lead_to_another_machine_says_so(
    debian: Host, upstreams: tuple[str, ...], basis: str
):
    scan(debian, with_edge(PLAIN, block("443 ssl", (RSA,), upstreams)))
    route = res("route", "two.example.test")
    assert related(route, "routes_to") == ["odoo18.service"]
    assert Relation.objects.get(source=route, kind="routes_to").basis == basis


def test_d6_a_cut_route_list_is_a_failed_probe_and_a_complete_one_adds_none(debian: Host):
    assert "edge.routes" not in scan(debian, with_edge(PLAIN)).probes
    cut = scan(debian, with_edge(PLAIN, truncated=True))
    assert cut.probes["edge.routes"] == {"status": "error", "detail": "truncated"}
    assert cut.partial


@pytest.mark.parametrize(
    ("kind", "target", "runtime"),
    [
        ("caddy", {"proxy_pass": ["127.0.0.1:8069"]}, "odoo18.service"),
        ("traefik", {"project": "shop", "service": "odoo"}, "shop/odoo"),
    ],
)
def test_certificates_and_relations_of_a_later_block_count_for_every_proxy(
    debian: Host, kind: str, target: dict[str, Any], runtime: str
):
    first_block = {**PLAIN, "kind": kind}
    later = {**block("443", (RSA,)), "kind": kind, **target}
    scan(debian, with_edge(first_block, later))
    assert stored_certificates() == [(RSA, "ok")]
    assert related(res("route", "two.example.test"), "routes_to") == [runtime]
