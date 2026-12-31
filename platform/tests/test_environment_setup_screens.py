"""What an environment's page is given about its server setup: the field, the two buttons, what the
dialog can ask for, and the record that outlives the operations."""

from typing import Any

import pytest

from base.tests.invitations_grants_helpers import api_as
from discovery.models import Resource
from fleet.agents import services
from fleet.agents.models import Agent
from fleet.tests.test_agent_endpoints import HEARTBEAT
from server_config import services as server_config
from server_config import setup
from server_config.models import EnvironmentSetup
from tests.deploy_check_helpers import World
from tests.test_server_setup import (
    NEIGHBOUR,
    applied,
    database,
    developer,
    looked,
    world,
)

pytestmark = pytest.mark.django_db
__all__ = ["world"]


ALLOW = "Open the server and choose Allow operations…"


def said(world: World, keys: list[str]) -> None:
    agent = Agent.objects.select_related("host").get(pk=world.agent.pk)
    beat = {**HEARTBEAT, "machine_id": agent.host.machine_id, "server": {"approval_keys": keys}}
    services.record_heartbeat(agent, beat)


def url(world: World, verb: str = "") -> str:
    one = f"/api/v1/models/tenancy.environment/{world.env.pk}"
    return f"{one}/actions/{verb}" if verb else one


def page(world: World, user: Any = None) -> dict[str, Any]:
    found: dict[str, Any] = api_as(user or world.admin).get(url(world)).json()
    return found


def state(world: World) -> str:
    return str(page(world)["server_setup"])


def buttons(world: World, user: Any = None) -> dict[str, Any]:
    found = page(world, user)["actions"]
    return {k: found[k] for k in ("set_up_server", "change_server_setup") if k in found}


def shown(state: dict[str, Any]) -> bool:
    return not state.get("hidden", False)


@pytest.fixture
def allowed(world: World) -> World:
    said(world, [server_config.public_key()])
    return world


def test_not_set_up_offers_the_header_button_only(allowed: World) -> None:
    assert state(allowed) == "Not set up"
    one = buttons(allowed)
    assert one["set_up_server"] == {"allowed": True}
    assert not shown(one["change_server_setup"])


def test_done_is_ready_and_the_button_moves_to_the_gear(allowed: World) -> None:
    applied(allowed, {"result": "done"})
    assert state(allowed) == "Ready: backups"
    one = buttons(allowed)
    assert one["change_server_setup"] == {"allowed": True}
    assert not shown(one["set_up_server"])
    kept = EnvironmentSetup.objects.get()
    assert (kept.part, kept.database, kept.database_number) == (
        "backup",
        "acme_prod",
        database(allowed),
    )
    assert (kept.control, kept.read_logs) == (False, False)


def test_a_lost_answer_is_settled_by_a_look_that_finds_nothing_to_do(allowed: World) -> None:
    looked(allowed, {"result": "nothing", "text": []})
    assert state(allowed) == "Ready: backups"
    looked(allowed, {"result": "nothing", "text": []}, action="remove")
    assert state(allowed) == "Not set up"
    assert not EnvironmentSetup.objects.exists()


@pytest.mark.parametrize("result", ["changed", "busy", "failed", "refused"])
def test_a_setup_that_did_not_do_it_leaves_it_not_set_up(allowed: World, result: str) -> None:
    applied(allowed, {"result": result, "reason": f"no {NEIGHBOUR}"})
    assert not EnvironmentSetup.objects.filter(set_up=True).exists()
    assert state(allowed) == ("Refused" if result == "refused" else "Not set up")
    assert NEIGHBOUR not in str(page(allowed))


def test_a_refused_look_says_refused_until_something_is_set_up(allowed: World) -> None:
    looked(allowed, {"result": "refused", "reason": f"role of {NEIGHBOUR}"})
    assert state(allowed) == "Refused"
    assert shown(buttons(allowed)["set_up_server"])
    applied(allowed, {"result": "done"})
    assert state(allowed) == "Ready: backups"


def test_how_much_else_is_reached_is_a_count_and_no_name(allowed: World) -> None:
    looked(allowed, {"result": "ready", "text": [NEIGHBOUR], "others": 2})
    assert state(allowed) == "Not set up. This Odoo's code can also reach 2 things of others."
    assert NEIGHBOUR not in str(page(allowed))


def test_without_the_right_the_state_and_no_button_and_no_server(allowed: World) -> None:
    applied(allowed, {"result": "done"})
    other = developer(allowed)
    found = page(allowed, other)
    assert found["server_setup"] == "Ready: backups"
    assert not any(shown(b) for b in buttons(allowed, other).values())
    assert api_as(other).post(url(allowed, "change_server_setup")).status_code in (403, 404, 409)


def test_without_the_agent_permission_the_button_is_grey_and_names_it(world: World) -> None:
    one = buttons(world)["set_up_server"]
    assert not one["allowed"] and shown(one) and "Allow operations…" in one["reason"]


def test_without_an_adopted_odoo_there_is_no_button(allowed: World) -> None:
    Resource.objects.filter(kind="runtime").update(state="discovered")
    assert not any(shown(b) for b in buttons(allowed).values())


@pytest.mark.parametrize(
    ("change", "word"),
    [
        ({"unit": "odoo17.service"}, "for another Odoo service"),
        ({"environment_kind": "development"}, "another kind"),
    ],
)
def test_outdated_says_what_changed(allowed: World, change: Any, word: str) -> None:
    applied(allowed, {"result": "done"})
    EnvironmentSetup.objects.update(**change)
    assert state(allowed).startswith("Outdated: ") and word in state(allowed)


def test_an_outdated_key_and_a_yes_taken_back(allowed: World) -> None:
    applied(allowed, {"result": "done"})
    said(allowed, ["A" * 43 + "="])
    assert state(allowed) == f"Outdated: the server has an old key of SHISO. {ALLOW}"
    said(allowed, [])
    # kept: a held agent may say so while the jobs stand, and "Take away" needs the record
    assert EnvironmentSetup.objects.exists()
    assert state(allowed) == f"Outdated: the server allows no operations from SHISO. {ALLOW}"


def test_what_the_dialog_is_given(allowed: World) -> None:
    given = api_as(allowed.admin).post(url(allowed, "set_up_server")).json()
    (service,) = given["services"]  # one of them is chosen in the window
    assert given["gone"] == []
    assert service["host"] == allowed.c.host.pk and service["unit"] == "odoo18.service"
    assert service["control"] is False and service["logs"] is False  # a right is not offered ticked
    assert service["ready"] == []
    backup = next(p for p in service["parts"] if p["key"] == "backup")
    assert backup["label"] == "Backups of a database"
    assert backup["databases"] == [{"id": database(allowed), "name": "acme_prod"}]
    assert [p["key"] for p in service["parts"]] == [k for k in setup.PARTS if setup.PARTS[k].label]
    applied(allowed, {"result": "done"})
    EnvironmentSetup.objects.update(control=False, read_logs=True)
    given = api_as(allowed.admin).post(url(allowed, "change_server_setup")).json()
    (service,) = given["services"]
    assert (service["control"], service["logs"]) == (False, True)
    assert service["ready"] == [
        {
            "part": "backup",
            "database": database(allowed),
            "name": "acme_prod",
            "label": "Backups of acme_prod",
        }
    ]


def test_the_form_has_the_field_and_the_two_buttons(world: World) -> None:
    text = str(api_as(world.admin).get("/api/v1/views/tenancy.Environment").json()["form"])
    assert "Server setup" in text and "Set up on server" in text and "Server setup…" in text


def test_an_order_that_finds_nothing_to_do_is_ready_too(allowed: World) -> None:
    applied(allowed, {"result": "nothing"})
    assert state(allowed) == "Ready: backups"


def test_a_later_check_that_is_not_refused_ends_refused(allowed: World) -> None:
    looked(allowed, {"result": "refused", "reason": "no"})
    looked(allowed, {"result": "ready", "text": ["a"]})
    assert state(allowed) == "Not set up"
