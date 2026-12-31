"""SCREENFIX in a browser: the screens the owner flagged, with screenshots for the walk."""

from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from base.accounts.models import Grant, Role, User
from base.tenancy.models import Environment
from base.tests.outbox_helpers import committed
from discovery.tests.discovery_access_helpers import seed_resource
from fleet.tests.agents_helpers import make_host

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]
SHOTS = Path(__file__).resolve().parents[2] / ".tmp/screenfix-shots"


def shot(page: Page, name: str) -> None:
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / f"{name}.png"), full_page=True)


def test_the_runtime_link_adds_to_the_trail_and_the_server_is_named_once(
    page: Page, live_server, ui_world
):
    env = ui_world["prod"]
    seed_resource(make_host("alpha-host"), "odoo-main", env)
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/environments/{env.pk}")
    summary = page.get_by_role("main")
    expect(summary.get_by_text("Runtime", exact=True)).to_be_visible()
    expect(summary.get_by_text("Host", exact=True)).to_have_count(0)
    shot(page, "environment-summary")
    summary.get_by_role("link", name="odoo-main").click()
    crumbs = page.get_by_role("navigation", name="Breadcrumb")
    expect(crumbs.first).to_contain_text("Production")
    shot(page, "environment-runtime-trail")


def test_the_secret_form_does_not_invite_a_saved_login(page: Page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/secrets/new")
    expect(page.locator("input[type=password]")).to_have_attribute("autocomplete", "new-password")
    for name in ("name", "description"):
        expect(page.locator(f"main :is(input, textarea)[name={name}]")).to_have_attribute(
            "autocomplete", "off"
        )
    page.get_by_role("button", name="Save").first.click()
    expect(page.locator("[data-state=error]").first).to_be_visible()
    shot(page, "secret-new-error")


def test_a_person_with_two_access_lines_has_a_table_of_levels_by_scope(
    page: Page, live_server, ui_world
):
    person = User.objects.create(username="screenfix-person")
    client = ui_world["prod"].client
    Grant.objects.create(user=person, role=Role.objects.get(key="developer"), client=client)
    Grant.objects.create(user=person, role=Role.objects.get(key="functional_consultant"))
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/access/{person.pk}")
    expect(page.get_by_role("heading", name="Permissions")).to_be_visible()
    table = page.get_by_role("region", name="Level by client and project").get_by_role("table")
    expect(table.get_by_role("columnheader")).to_have_text(
        ["Permission", f"Developer on {client.name} (client)", "Functional consultant"]
    )
    expect(table.get_by_role("rowheader").first).to_be_visible()
    shot(page, "person-permissions")
    assert Environment.objects.exists()
