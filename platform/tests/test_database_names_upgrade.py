# ruff: noqa: F811
"""Records from before a database had the name its services call it by: the real migration, then
real scans. Each client's people then see what they would see on a new installation."""

import json
from typing import Any

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from base.accounts.models import Grant, Role, RoleCapability
from base.tests.authority_helpers import world as world
from base.tests.discovery_ingest_helpers import outputs
from base.tests.invitations_grants_helpers import api_as, make_user
from discovery.models import Relation, Resource
from discovery.tests.discovery_adoption_helpers import Ctx, scan
from discovery.tests.discovery_adoption_helpers import c as c
from discovery.tests.test_scoped_adoption_shared_server import (
    ENDPOINTS,
    relation_ends,
    two_clients_one_remote_database_server,
)
from monitoring.logs import sources
from monitoring.tests.test_logs import people as people
from monitoring.tests.test_logs_known_server import unit

from .test_database_server_identity import A, B, a, b, server  # noqa: F401

pytestmark = pytest.mark.django_db
BEFORE = "0008_keep_rules"
PAGE = "/api/v1/models/discovery.resource/"


def migrate(target: str | None = None) -> Any:
    """Inside the test's own transaction, which takes the tables back too. An upgrade ends one after
    each migration, so what waits for that end is asked for here."""
    connection.check_constraints()
    target = target or MigrationExecutor(connection).loader.graph.leaf_nodes("discovery")[0][1]
    for name in ("0009_relation_since", target):
        MigrationExecutor(connection).migrate([("discovery", name)])
        connection.check_constraints()
    return MigrationExecutor(connection).loader.project_state([("discovery", target)]).apps


def one_record_for_both(hosts: dict[str, Any], first: str, place: str, written: str) -> None:
    """What x and z call `place` as one record on the server scanned first, as it was before."""
    old = migrate(BEFORE)
    resources = old.get_model("discovery", "Resource").objects
    relations = old.get_model("discovery", "Relation").objects
    start = {name: f"pg@h{host.pk}/{place}:5432" for name, host in hosts.items()}
    for kept in resources.filter(identity__startswith=start["z"]):
        rest = kept.identity.removeprefix(start["z"])
        double = resources.get(identity=start["x"] + rest)
        relations.filter(source=double, kind="on_server").delete()
        relations.filter(source=double).update(source=kept)
        relations.filter(target=double).update(target=kept)
        double.delete()
        kept.identity, kept.host_id = f"pg@{written}{rest}", hosts[first].pk
        kept.attributes = kept.attributes | {"endpoint": written}
        kept.save()
    migrate()


def remote(written: str) -> dict[str, Any]:
    out = json.loads(json.dumps(outputs("debian", "odoo_files-mirrored")))
    host, _, port = written.rpartition(":")
    for output in out.values():
        for config in output.get("configs", {}).get("items", []):
            if config["fields"].get("db_user") == "odoo19":
                config["fields"] |= {"db_host": host, "db_port": port}
    return dict(out)


def person(c: Ctx, client: Any, scans: bool) -> Any:
    for capability, level in (
        ("adopt_inventory", "none" if scans else "assigned"),
        ("discover_hosts", "all" if scans else "none"),
    ):
        RoleCapability.objects.filter(role__key="developer", capability=capability).update(
            level=level
        )
    user = make_user("reads")
    Grant.objects.create(user=user, role=Role.objects.get(key="developer"), client=client)
    return api_as(user)


ORDERS = (("x", "z"), ("z", "x"))
CASES = [  # whose it is, the server scanned first before, the order of the scans after
    ("z", first, order, scans, "db.remote", "db.remote:5432")
    for first in ("x", "z") for order in ORDERS for scans in (False, True)
] + [
    ("x", "x", ("z", "x"), scans, place, written)
    for scans in (False, True)
    for place, written in (
        ("db.remote", "DB.Remote:False"), ("10.0.0.5", "::ffff:10.0.0.5:5432"),
        ("h999999", "h999999:5432"),
    )
]  # fmt: skip


@pytest.mark.parametrize(("owner", "first", "order", "scans", "place", "written"), CASES)
def test_an_assigned_database_stays_its_clients_after_the_upgrade(
    c: Ctx, owner, first, order, scans, place, written
):
    hosts = two_clients_one_remote_database_server(c, ("x", "z"), place)
    mine, theirs = {"x": (c.env_a, c.env_b), "z": (c.env_b, c.env_a)}[owner]
    row = hosts["z"].resources.get(kind="database", name="acme_main")
    done = c.post(c.admin_api, row, "accept", {"environment": mine.pk})
    assert done.status_code == 200, done.content
    one_record_for_both(hosts, first, place, written)
    other = person(c, theirs.client, scans)

    def nothing_to_see() -> None:
        rows = Resource.objects.filter(
            kind="database", name="acme_main", identity__endswith=":5432/acme_main"
        ) | Resource.objects.filter(pk=row.pk)
        rows = rows.exclude(identity__startswith=f"pg@h{c.host.pk}:")
        ids = {r.pk for r in rows}
        for r in rows:
            assert other.get(f"{PAGE}{r.pk}").status_code == 404, r.identity
            taken = c.post(other, r, "accept", {"environment": theirs.pk})
            assert taken.status_code in (403, 404), r.identity
        for url in ENDPOINTS:
            for asked in (url, f"{url}&search=acme_main"):
                assert not ids & {r["id"] for r in other.get(asked).json()["results"]}, asked
        assert not ids & relation_ends(other)

    nothing_to_see()
    for name in order:
        scan(hosts[name], remote(written))
        nothing_to_see()
    row.refresh_from_db()
    assert row.environment_id == mine.pk
    found = hosts["x" if owner == "z" else "z"].resources.get(
        kind="database", identity__endswith=f"/{place}:5432/acme_main"
    )
    done = c.post(c.admin_api, found, "accept", {"environment": theirs.pk})
    assert done.status_code == 200, done.content
    assert other.get(f"{PAGE}{found.pk}").status_code == 200  # an administrator has said so


@pytest.mark.parametrize("place", ["db.remote", "10.0.0.5", "/var/run/postgresql"])
def test_the_upgrade_can_be_undone_and_done_again(c: Ctx, place):
    two_clients_one_remote_database_server(c, ("x", "z"), place)
    names = Resource.objects.exclude(place_name=None).values_list("pk", "place_name__text")
    before = dict(names)
    assert before and Resource.objects.filter(kind="database", place_name=None).exists()
    for _ in range(2):
        migrate(BEFORE)
        migrate()
        assert dict(names) == before


def test_a_service_that_changed_hands_before_the_upgrade(server, world, people, a, b):
    """It served A's database, now B's, and an administrator said so. B reads from the upgrade on,
    and the service is not A's again because a scan finds it on A's database once more."""
    server.scan([], {"odoo": ("localhost", "odoo")}, [unit("odoo")])
    server.adopt({"odoo.service": world.envs[A]})
    server.scan([], {"odoo": ("localhost", "b"), "o2": ("localhost", "x")},
                [unit("odoo"), unit("o2")])  # fmt: skip
    server.adopt({"odoo.service": world.envs[B], "o2.service": world.envs[A]})
    service = server.row("odoo.service")
    old = migrate(BEFORE)
    links = old.get_model("discovery", "Relation").objects.filter(source_id=service.pk)
    links.filter(kind="served").update(kind="serves")
    links.filter(kind="serves").update(basis="administrator")
    assert links.filter(kind="serves").count() == 2
    migrate()
    page = f"{PAGE}{service.pk}"
    assert api_as(people["a"]).get(page).status_code == 404
    assert api_as(people["b"]).get(page).status_code == 200
    assert server.serves("odoo.service") == {b}

    def since(environment: int) -> list[int]:
        found = sources.for_subject(server.agent.host_id, environment, lambda e: e <= {environment})
        return [s.since for s in found if s.kind == "journal"]

    assert all(since(b)) and len(since(b)) == 1
    assert since(a) == [0]  # `o2` never was another client's: all of its lines
    server.scan([], {"odoo": ("localhost", "odoo"), "o2": ("localhost", "x")},
                [unit("odoo"), unit("o2")])  # fmt: skip
    assert None in server.serves("odoo.service")
    migrate(BEFORE)
    migrate()
    assert None in server.serves("odoo.service")
    assert Relation.objects.filter(source=service, kind="serves").count() == 2
