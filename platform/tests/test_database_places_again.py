# ruff: noqa: F811
"""More of which records may be one and the same database: names that no longer hold, records that
several servers had before an upgrade, and what counts as this server."""

import pytest

from base.tests.authority_helpers import world as world
from discovery import database_server
from discovery.models import PlaceName, Relation, Resource
from discovery.tests.discovery_adoption_helpers import Ctx
from discovery.tests.discovery_adoption_helpers import c as c
from monitoring.tests.test_logs import people as people
from monitoring.tests.test_logs_known_server import offered, unit

from .test_database_names_upgrade import ORDERS
from .test_database_names_upgrade import (
    test_an_assigned_database_stays_its_clients_after_the_upgrade as upgrade,
)
from .test_database_server_identity import A, B, Server, a, named, plain, server  # noqa: F401

pytestmark = pytest.mark.django_db
SOCKET = "/var/run/postgresql"


@pytest.mark.parametrize("first", ["x", "z"])
@pytest.mark.parametrize("order", ORDERS)
@pytest.mark.parametrize("scans", [False, True])
def test_a_socket_record_of_two_servers_stays_with_its_client(c: Ctx, first, order, scans):
    upgrade(c, "z", first, order, scans, SOCKET, f"{SOCKET}:5432")


def test_a_name_that_no_longer_holds_is_taken_away(server):
    for _ in range(2):
        server.scan([], {"odoo": ("localhost", "odoo")}, [unit("odoo")])
        row = server.database("odoo.service")
        assert row.place_name is None
        row.place_name = PlaceName.objects.get_or_create(text="db:5432/odoo")[0]
        row.save(update_fields=["place_name"])
    server.scan([], {"odoo": ("localhost", "odoo")}, [unit("odoo")])
    assert server.database("odoo.service").place_name is None


def test_the_default_networks_gateway_names_no_server_elsewhere(server):
    server.scan([plain("a-odoo", "172.17.0.2", **named("172.17.0.1"))], {"a-odoo": (None, "odoo")})
    assert server.database("a-odoo").place_name is None


def test_an_old_gateway_record_is_forgotten_once_a_whole_scan_missed_it(server, world):
    server.scan([plain("a-odoo", "172.17.0.2", **named("172.17.0.1"))], {"a-odoo": (None, "odoo")})
    server.scan([], {"odoo": ("localhost", "mine")}, [unit("odoo")])
    server.accept(server.row("odoo.service"))  # the container's service is gone: nothing to accept
    server.accept(server.database("odoo.service"), environment=world.envs[A].pk)

    def isolation() -> str:
        return str(server.used("odoo.service").target.derived["isolation"])

    assert isolation() == "own"
    server.cut = True  # containers were left out: the gateway's may be one of them
    server.scan([], {"odoo": ("localhost", "mine")}, [unit("odoo")])
    assert isolation() == "unknown"
    server.cut = False
    server.scan([], {"odoo": ("localhost", "mine")}, [unit("odoo")])
    assert isolation() == "own"


def test_the_shared_name_stays_when_the_service_has_left_the_former_record(server, world):
    """A record from before an upgrade, which two servers used, and one of them has it anew."""
    hosts, units = {"odoo": (SOCKET, "odoo,other")}, [unit("odoo")]
    server.scan([], hosts, units)
    service = server.row("odoo.service")
    new = Resource.objects.get(kind="database", name="odoo")
    former = Resource.objects.get(pk=new.pk)
    former.pk, former.identity = None, f"pg@{SOCKET}:5432/odoo"
    former.environment, former.state = world.envs[B], "adopted"
    former.place_name = None
    former._state.adding = True  # a row of its own, made by the test
    former.save()
    Relation.objects.create(
        kind="serves", source=service, target=former, last_scan=service.last_scan, basis="x"
    )

    def names() -> set[str | None]:
        rows = Resource.objects.filter(pk__in=[new.pk, former.pk])
        return set(rows.values_list("place_name__text", flat=True))

    server.scan([], hosts, units)
    assert names() == {f"{SOCKET}:5432/odoo"}
    server.accept(server.row("odoo.service"))
    server.accept(Resource.objects.get(name="other"), environment=world.envs[A].pk)
    assert Relation.objects.filter(kind="served", target=former).exists()
    for _ in range(2):
        server.scan([], hosts, units)
        assert names() == {f"{SOCKET}:5432/odoo"}


@pytest.mark.parametrize("word", ["p" * 101 + ".lan", "P" * 240 + ".lan"])
def test_a_long_host_has_one_name_for_a_container_and_for_a_unit(word):
    containers = database_server.Containers(1, [plain("odoo", "172.17.0.2")])
    names = []
    for asking in (None, containers.items[0]):
        place, basis, _ = database_server.locate(containers, "odoo", asking, word)
        names.append(database_server.place_name(place, basis, "odoo", asking, word))
    assert names == [word.lower()] * 2  # as the records from before an upgrade are named


def test_a_public_address_named_unclearly_by_a_second_server_ends_what_was_certain(people, world):
    first, second = Server(people), Server(people)
    first.scan([], {"odoo": ("9.9.9.9", "odoo")}, [unit("odoo")])
    first.adopt({"odoo.service": world.envs[A]})
    assert offered(people["a"], world.envs[A]) == {"odoo:odoo.service"}
    unclear = unit("o2")
    unclear["process"]["option_names"] = ["db-filter"]
    second.scan([], {"o2": ("9.9.9.9", "odoo")}, [unclear])
    assert None in first.serves("odoo.service")
    assert offered(people["a"], world.envs[A]) == set()
