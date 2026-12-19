# ruff: noqa: E501
"""M06-3 (7), (h): the Incidents page in a real browser: the list, a filter, and acknowledging an
incident with a note; and a person of one client sees only that client's incidents.

Assumed words, from the brief and owner choices Q17: the page is `/incidents` under the Monitoring
menu, the button is "Acknowledge", the dialog asks for a "Note", and the state filters are named
Open, Acknowledged and Recovered."""

import re
from types import SimpleNamespace
from typing import Any

import pytest
from playwright.sync_api import expect

from base.accounts.models import Grant, Role
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import make_admin, make_user
from base.tests.m02_world import ensure_roles
from base.tests.outbox_helpers import committed
from monitoring.tests.alerts_helpers import make_incident, model

from .test_u4a_e2e import authenticate
from .test_web_e2e import page as page  # noqa: F401

pytestmark = [pytest.mark.e2e, committed]


def incidents(world: SimpleNamespace) -> dict[str, Any]:
    return {
        "a": make_incident(environment=world.envs["A1-stg"], severity="critical", subject="A1-stg: service stopped"),
        "b": make_incident(environment=world.envs["B1-stg"], severity="warning", event_type="endpoint_failing", subject="B1-stg: endpoint failing"),
        "done": make_incident(environment=world.envs["A1-prod"], state="recovered", subject="A1-prod: service stopped"),
    }  # fmt: skip


def test_an_administrator_lists_filters_and_acknowledges_an_incident(page, live_server, world):  # noqa: F811
    ensure_roles()
    found = incidents(world)
    authenticate(page, live_server, make_admin("incidents-admin"))
    page.goto(live_server.url + "/incidents")
    expect(page.get_by_role("heading", name="Incidents", exact=True)).to_be_visible()
    expect(page.get_by_text("A1-stg: service stopped")).to_be_visible()
    expect(page.get_by_text("B1-stg: endpoint failing")).to_be_visible()

    page.get_by_label("Search this list", exact=True).click()
    panel = page.get_by_role("dialog", name="Search options", exact=True)
    panel.get_by_role("region", name="Filters", exact=True).get_by_role(
        "button", name=re.compile(r"^Recovered$", re.I)
    ).click()
    expect(page.get_by_text("A1-prod: service stopped")).to_be_visible()
    expect(page.get_by_text("A1-stg: service stopped")).to_have_count(0)
    page.keyboard.press("Escape")

    page.goto(f"{live_server.url}/incidents/{found['a'].pk}")
    page.get_by_role("button", name="Acknowledge", exact=True).click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("button", name="Acknowledge", exact=True).click()
    expect(dialog.get_by_text("Write the note.")).to_be_visible()  # nothing is sent without a note
    dialog.get_by_role("textbox", name=re.compile("Note")).fill("Restarting at noon")
    dialog.get_by_role("button", name="Acknowledge", exact=True).click()
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(page.get_by_text("Restarting at noon")).to_be_visible()
    stored = model("Incident").objects.get(pk=found["a"].pk)
    assert (stored.state, stored.acknowledged_note) == ("acknowledged", "Restarting at noon")


def test_a_person_of_one_client_sees_only_that_clients_incidents_in_the_browser(
    page, live_server, world
):  # noqa: F811
    ensure_roles()
    incidents(world)
    ops = make_user("incidents-ops-b")
    Grant.objects.create(user=ops, role=Role.objects.get(key="operations"), client=world.b)
    authenticate(page, live_server, ops)
    page.goto(live_server.url + "/incidents")
    expect(page.get_by_text("B1-stg: endpoint failing")).to_be_visible()
    expect(page.get_by_text("A1-stg: service stopped")).to_have_count(0)
    expect(page.get_by_text("A1-prod: service stopped")).to_have_count(0)
