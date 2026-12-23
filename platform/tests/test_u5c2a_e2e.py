"""U5c2a in the built browser app: servers catalogue, add server, title fold, toolbar, panels."""

from pathlib import Path

import pytest
from django.utils import timezone
from playwright.sync_api import Locator, Page, expect

from base.accounts.models import Grant, Role, User
from base.tenancy.models import Environment
from base.tests.outbox_helpers import committed
from discovery.tests.discovery_access_helpers import seed_resource
from fleet.agents.models import Host

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import browser_errors as browser_errors
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled, viewport_bounds
from .test_web_e2e import axe
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]
ARTIFACTS = Path(__file__).resolve().parents[2] / ".tmp/u5c2a"
WIDTHS = [1280]


def capture(page: Page, name: str, width: int, *, check_axe: bool = True) -> None:
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    viewport_bounds(page, width)
    if check_axe:
        axe(page)
    page.screenshot(path=str(ARTIFACTS / f"{name}-{width}.png"), full_page=True)


@pytest.fixture
def servers(ui_world):
    admin = ui_world["users"]["administrator"]
    muscat = Host.objects.create(
        name="muscat-1",
        location="Muscat",
        provider="Contabo",
        created_by=admin,
        state="enrolled",
        enrolled_at=timezone.now(),
    )
    Host.objects.create(name="muscat-2", location="Muscat", created_by=admin)
    Host.objects.create(name="spare", created_by=admin)
    seed_resource(muscat, "muscat-db", ui_world["envs"][0])
    return muscat


def box(locator: Locator) -> dict[str, float]:
    found = locator.bounding_box()
    assert found
    return {key: float(found[key]) for key in ("x", "y", "width", "height")}


@pytest.mark.parametrize("width", WIDTHS)
def test_servers_cards_list_grouping_and_add_server(page, live_server, ui_world, servers, width):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"{live_server.url}/hosts?view=card")
    settled(page)
    cards = page.get_by_role("list", name="Servers", exact=True)
    expect(cards.get_by_role("listitem")).to_have_count(3)
    first = cards.get_by_role("listitem").filter(has_text="muscat-1")
    expect(first).to_contain_text("Muscat, Contabo")
    expect(first).to_contain_text("1 adopted resource")
    expect(first).to_contain_text("Last heartbeat")
    # enrolled, but its agent never reported
    expect(first.get_by_role("img", name="Offline")).to_be_visible()
    if width == 1280:
        expect(
            page.get_by_role("navigation", name="Main menu").get_by_role("button", name="Servers")
        ).to_be_visible()
    capture(page, "panel-servers-cards", width)
    page.goto(f"{live_server.url}/hosts?view=list")
    settled(page)
    if width == 1280:
        expect(page.get_by_role("columnheader", name="Location")).to_be_visible()
    capture(page, "servers-list", width)
    page.goto(f"{live_server.url}/hosts?view=list&group_by=location")
    settled(page)
    expect(page.get_by_role("button", name="Muscat (2)", exact=True)).to_be_visible()
    expect(page.get_by_role("button", name="No location (1)", exact=True)).to_be_visible()
    capture(page, "servers-grouped-location", width)
    page.get_by_role("button", name="Muscat (2)", exact=True).click()
    expect(page.get_by_text("muscat-2")).to_be_visible()
    page.goto(f"{live_server.url}/hosts?view=card")
    settled(page)
    page.get_by_role("button", name="Add server", exact=True).click()
    dialog = page.get_by_role("dialog", name="Add server")
    dialog.get_by_role("textbox", name="Name", exact=True).fill("salalah-1")
    dialog.get_by_role("textbox", name="Location", exact=True).fill("Salalah")
    dialog.get_by_role("textbox", name="Provider", exact=True).fill("Omantel")
    dialog.get_by_role("button", name="Create", exact=True).click()
    command = page.locator("[data-install-command]")
    expect(command).to_contain_text("/agent/v1/install.sh | sudo sh -s -- --url ")
    token = page.locator("[data-install-token]")
    assert len(token.text_content() or "") >= 40
    assert (token.text_content() or "") not in (command.text_content() or "")
    expect(page.get_by_role("dialog")).to_contain_text("expires at")
    expect(page.get_by_role("button", name="Copy command")).to_be_visible()
    capture(page, "servers-add-command", width)
    page.get_by_role("button", name="Done", exact=True).click()
    expect(page.get_by_role("dialog")).to_have_count(0)
    host = Host.objects.get(name="salalah-1")
    assert (host.location, host.provider, host.state) == ("Salalah", "Omantel", "pending")
    expect(page.get_by_role("listitem").filter(has_text="salalah-1")).to_be_visible()


def test_server_record_edit_and_revoke_in_the_gear_menu(page, live_server, ui_world, servers):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/hosts/{servers.pk}")
    settled(page)
    expect(page.get_by_text("Several clients")).to_have_count(0)
    expect(page.get_by_text("Acme Trading")).to_be_visible()
    page.get_by_role("button", name="Record actions").click()
    page.get_by_role("menuitem", name="Revoke").click()
    dialog = page.get_by_role("dialog", name="Revoke muscat-1?")
    dialog.get_by_role("button", name="Revoke").click()
    expect(page.get_by_role("dialog")).to_have_count(0)
    servers.refresh_from_db()
    assert servers.state == "revoked"
    # the shared loading button makes react-aria announce "pending"; its live region empties itself
    expect(page.locator("[role=log] [role=img]")).to_have_count(0, timeout=15_000)
    axe(page)


@pytest.mark.parametrize("width", WIDTHS)
def test_projects_title_fold_toolbar_and_trail_on_records(page, live_server, ui_world, width):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.set_viewport_size({"width": width, "height": 900})
    for view in ("card", "list"):
        page.goto(f"{live_server.url}/projects?view={view}")
        settled(page)
        expect(page.locator('nav[aria-label="Breadcrumb"]')).to_have_count(0)
        toolbar = page.get_by_role("region", name="List search and pages", exact=True)
        frame = box(page.locator("[data-page-frame]"))
        above = [
            item
            for item in page.locator("main").get_by_text("Projects", exact=True).all()
            if item.is_visible() and box(item)["y"] < frame["y"] + frame["height"]
        ]
        assert len(above) == 1, above
        capture(page, f"panel-projects-{view}", width)
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    toolbar.screenshot(path=str(ARTIFACTS / f"projects-toolbar-{width}.png"))
    production = ui_world["prod"]
    page.goto(f"{live_server.url}/environments/{production.pk}")
    settled(page)
    assert page.locator('nav[aria-label="Breadcrumb"] li').count() >= 1


def test_panels_close_on_outside_pointer_and_stay_open_inside(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/projects?view=list")
    settled(page)
    heading = page.get_by_role("heading", level=1, name="Projects", exact=True)
    search = page.get_by_role("combobox", name="Search this list")
    panel = page.get_by_role("dialog", name="Search options")
    search.click()
    expect(panel).to_be_visible()
    search.click()
    expect(panel).to_be_visible()
    heading.click()
    expect(panel).to_be_hidden()
    search.click()
    expect(panel).to_be_visible()
    page.keyboard.press("Escape")
    expect(panel).to_be_hidden()
    header = page.get_by_role("combobox", name="Search projects, servers and everything else")
    results = page.get_by_role("heading", name="Commands", exact=True)
    header.click()
    expect(results).to_be_visible()
    header.click()
    expect(results).to_be_visible()
    heading.click()
    expect(results).to_be_hidden()


@pytest.mark.parametrize("width", WIDTHS)
def test_operation_record_control_row_for_a_consultant(page, live_server, ui_world, width):
    consultant = User.objects.create(username="u5c2a-consultant")
    client = Environment.objects.get(pk=ui_world["envs"][0].pk).client
    Grant.objects.create(
        user=consultant, role=Role.objects.get(key="functional_consultant"), client=client
    )
    authenticate(page, live_server, consultant)
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"{live_server.url}/operations")
    settled(page)
    page.locator("main a[href^='/operations/']").first.click()
    page.wait_for_url("**/operations/*")
    settled(page)
    approve = page.get_by_role("button", name="Approve", exact=True)
    expect(approve).to_have_attribute("aria-disabled", "true")
    tooltip = page.get_by_role("tooltip")
    expect(tooltip).to_be_hidden()
    approve.hover()
    expect(tooltip).to_be_visible()
    expect(tooltip).to_contain_text("Your role does not allow approving")
    page.mouse.move(0, 0)
    expect(tooltip).to_be_hidden()
    expect(page.get_by_role("button", name="New", exact=True)).to_have_count(0)
    capture(page, "panel-operation-record", width)


@pytest.mark.parametrize("width", WIDTHS)
def test_environment_record_control_panel_rows(page, live_server, ui_world, width):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"{live_server.url}/environments/{ui_world['prod'].pk}")
    settled(page)
    expect(page.locator("main h1")).to_have_count(1)
    capture(page, "panel-environment-record", width)


def test_new_is_absent_where_the_consultant_cannot_create(page, live_server, ui_world):
    consultant = User.objects.create(username="u5c2a-panel-consultant")
    client = Environment.objects.get(pk=ui_world["envs"][0].pk).client
    Grant.objects.create(
        user=consultant, role=Role.objects.get(key="functional_consultant"), client=client
    )
    authenticate(page, live_server, consultant)
    page.goto(f"{live_server.url}/environments/{ui_world['envs'][0].pk}")
    settled(page)
    allowed = page.evaluate(
        "fetch('/api/v1/views/tenancy.Environment').then(r => r.json()).then(v => v.create.allowed)"
    )
    expect(page.get_by_role("button", name="New", exact=True)).to_have_count(1 if allowed else 0)
