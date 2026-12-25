"""A database record holds one shared name, and it must stay the one that ties it to another
client's record: the scan's, or the former record's when the scan knows only this server's own."""

from typing import Any

import pytest

from base.accounts.models import Grant, Role, RoleCapability
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_user
from discovery.models import Relation, Resource
from monitoring.tests.test_logs import people as people
from monitoring.tests.test_logs_known_server import unit

from .test_database_server_identity import A, B, Server

pytestmark = pytest.mark.django_db
PAGE = "/api/v1/models/discovery.resource/"
SOCKET = "/var/run/postgresql"


def says(name: str, unclear: bool = False, **variables: str) -> dict[str, Any]:
    u = unit(name)
    u["process"]["option_names"] = ["db_host"] if variables else []
    u["process"]["database"] = {"command": {}, "variables": variables, "script": False,
                                "unclear": unclear, "own_names": []}  # fmt: skip
    return u


def person(client: Any, scans: bool) -> Any:
    """Of client A: one who adopts what is assigned to him, or one who runs scans."""
    for capability, level in (("adopt_inventory", "none" if scans else "assigned"),
                              ("discover_hosts", "all" if scans else "none")):  # fmt: skip
        RoleCapability.objects.filter(role__key="developer", capability=capability).update(
            level=level
        )
    user = make_user("reads")
    Grant.objects.create(user=user, role=Role.objects.get(key="developer"), client=client)
    return api_as(user)


def hidden(world: Any, row: Resource, scans: bool) -> None:
    api = person(world.envs[A].client, scans)
    assert api.get(f"{PAGE}{row.pk}").status_code == 404
    found = api.get(f"{PAGE}?page_size=100&search=acme").json()["results"]
    assert row.pk not in {r["id"] for r in found}
    accept = api.post(
        f"{PAGE}{row.pk}/actions/accept", {"environment": world.envs[A].pk}, format="json"
    )
    assert accept.status_code in (403, 404)
    row.refresh_from_db()
    assert row.environment_id is None


def bs_server(people: Any, world: Any, host: str) -> None:
    z = Server(people)
    z.scan([], {"oz": (host, "acme")}, [says("oz")])
    z.adopt({"oz.service": world.envs[B]})


def as_own(x: Server, world: Any) -> None:
    """A has a database of his own on x, so that he may see x's server."""
    x.accept(x.row("o3.service"))
    x.accept(x.database("o3.service"), environment=world.envs[A].pk)


@pytest.mark.parametrize("scans", [False, True])
@pytest.mark.parametrize("host", ["db.remote", "10.0.0.5"])
def test_two_services_that_turn_out_to_use_a_remote_database(people, world, scans, host):
    bs_server(people, world, host)
    x = Server(people)
    hosts = {"o1": (None, "acme"), "o2": (None, "acme"), "o3": (None, "mine")}
    x.scan([], hosts, [says("o1"), says("o2"), says("o3")])
    as_own(x, world)
    x.scan([], hosts, [says("o1", PGHOST=host), says("o2", PGHOST=host), says("o3")])
    hidden(world, x.database("o1.service"), scans)


@pytest.mark.parametrize("scans", [False, True])
def test_one_service_there_and_back(people, world, scans):
    bs_server(people, world, "db.remote")
    x = Server(people)
    hosts = {"o1": (None, "acme"), "o3": (None, "mine")}
    there = [says("o1", PGHOST="db.remote"), says("o3")]
    x.scan([], hosts, there)
    as_own(x, world)
    x.scan([], hosts, [says("o1"), says("o3")])
    x.scan([], hosts, there)
    hidden(world, x.database("o1.service"), scans)


@pytest.mark.parametrize("scans", [False, True])
def test_the_former_record_at_localhost_was_bs(people, world, scans):
    x = Server(people)
    hosts = {"o1": (None, "acme"), "o2": (None, "acme")}
    x.scan([], hosts, [says("o1"), says("o2")])
    x.accept(x.row("o1.service"))
    x.accept(x.row("o2.service"))
    x.accept(x.database("o1.service"), environment=world.envs[B].pk)
    x.scan([], hosts, [says("o1", PGHOST="db.remote"), says("o2", PGHOST="db.remote")])
    hidden(world, x.database("o1.service"), scans)


def test_a_service_under_another_name_keeps_the_shared_socket_name(people, world):
    """Before an upgrade one record stood for both servers, and B has it."""
    x = Server(people)
    hosts = {"odoo": (SOCKET, "acme"), "o3": (None, "mine")}
    x.scan([], hosts, [says("odoo"), says("o3")])
    as_own(x, world)
    service = x.row("odoo.service")
    old = x.database("odoo.service")
    old.pk, old.identity = None, f"pg@{SOCKET}:5432/acme"
    old.host_id = Server(people).agent.host.pk
    old.environment, old.state, old.place_name = world.envs[B], "adopted", None
    old._state.adding = True
    old.save()
    Relation.objects.create(
        kind="serves", source=service, target=old, last_scan=service.last_scan, basis="literal"
    )
    x.scan([], hosts, [says("odoo"), says("o3")])
    x.scan([], {"odoo16": (SOCKET, "acme"), "o3": (None, "mine")}, [says("odoo16"), says("o3")])
    hidden(world, x.database("odoo16.service"), False)


def test_a_service_is_certain_again_once_its_start_is_plain(people, world):
    """What an administrator does about a start script: the unit starts Odoo itself."""
    x = Server(people)
    hosts = {"o1": (None, "acme")}
    x.scan([], hosts, [says("o1", unclear=True)])
    x.adopt({"o1.service": world.envs[A]})
    assert x.serves("o1.service") == {None}
    x.scan([], hosts, [says("o1")])
    assert x.serves("o1.service") == {world.envs[A].pk}
