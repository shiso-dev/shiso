"""U5c3b browser proof (decision 0128): the part 0 review fixes, "Add existing environment" from a
project, the Operations tab, a separation item in Attention and the three-role journeys
(administrator, developer, functional consultant; the client user comes with U5d). Captures go to
`.tmp/u5c3b/`."""

import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from playwright.sync_api import Locator, Page, expect

from base.accounts.models import Grant, Role, RoleCapability, User
from base.tenancy.models import Environment, Project
from base.tests.outbox_helpers import committed
from discovery.derive import derive
from discovery.models import Resource
from fleet.operations import services
from fleet.operations.models import Operation, OperationTarget

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import browser_errors as browser_errors
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled, ui_gates, viewport_bounds
from .test_u5c3a_e2e import Found
from .test_u5c3a_e2e import found as found
from .test_web_e2e import axe
from .test_web_e2e import page as page
from .ui_select import choose, select_button  # noqa: F401

pytestmark = [pytest.mark.e2e, committed]
ARTIFACTS = Path(__file__).resolve().parents[2] / ".tmp/u5c3b"
WIDTHS = [1280]
K = Resource.Kind
FOREIGN = ("Beta ERP", "Beta Foods", "beta_cand", "mixed_b")
SEARCH = "Search projects, servers and everything else"


@pytest.fixture
def world(found: Found, ui_world):
    """Both clients' databases on one Odoo service, a second mixed service whose Beta database a
    scoped adopter must never see named, one operation per client and the three roles."""
    site = found.site
    Resource.objects.filter(name="beta_cand").update(state="adopted", environment=found.beta_prod)
    mixed_b = site.database("mixed_b", found.beta_prod)
    mixed_a = site.database("mixed_a", None, state="candidate")
    site.runtime("odoo-mixed", mixed_a, mixed_b)
    derive(site.scan, Resource.objects.filter(host=found.host))
    for role in ("functional_consultant", "developer"):
        for capability, level in (("discover_hosts", "all"), ("adopt_inventory", "assigned")):
            RoleCapability.objects.filter(role__key=role, capability=capability).update(level=level)
    consultant = User.objects.create(username="u5c3b-consultant")
    Grant.objects.create(
        user=consultant, role=Role.objects.get(key="functional_consultant"), client=found.acme
    )
    admin = ui_world["users"]["administrator"]
    for key, env in (("acme", found.acme_prod), ("beta", found.beta_prod)):
        services.create_operation(
            admin,
            action_type="noop.echo",
            action_version=1,
            targets=[{"type": "environment", "id": env.pk}],
            arguments={"message": f"{key} check"},
            idempotency_key=f"u5c3b-{key}",
        )
    scan = Operation.objects.create(
        principal=admin, action_type="host.discover", action_version=1,
        idempotency_key="u5c3b-host", request_hash="x", targets=[], state="succeeded",
    )  # fmt: skip
    OperationTarget.objects.create(operation=scan, target_host=found.host)
    users = {
        "administrator": admin,
        "developer": ui_world["users"]["developer"],
        "consultant": consultant,
    }
    return SimpleNamespace(found=found, users=users, ui=ui_world)


def capture(page: Page, name: str, width: int) -> None:
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    viewport_bounds(page, width)
    axe(page)
    page.screenshot(path=str(ARTIFACTS / f"{name}-{width}.png"), full_page=True)


def gates(page: Page, name: str, route: str, width: int) -> None:
    failures: list[str] = []
    ui_gates(page, name, route, width, failures)
    assert failures == [], "\n".join(failures)


def go(page: Page, live_server: Any, route: str, width: int = 1280) -> None:
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(live_server.url + route)
    settled(page)


def no_foreign(page: Page, role: str) -> None:
    if role != "administrator":
        shown = page.content()
        assert [word for word in FOREIGN if word in shown] == [], page.url


def routes_of(page: Page, live_server: Any) -> set[str]:
    tree = page.request.get(live_server.url + "/api/v1/navigation?version=2").json()
    return {item["route"] for app in tree["apps"] for item in app["items"]}


def dialog(page: Page) -> Locator:
    return page.get_by_role("dialog", name="Add existing environment")


def open_dialog(page: Page, live_server: Any, found: Found, width: int = 1280) -> Locator:
    go(page, live_server, f"/projects/{found.acme_prod.project_id}?view=workspace", width)
    page.get_by_role("button", name="Add existing environment", exact=True).click()
    box = dialog(page)
    expect(box).to_be_visible()
    return box


def step_checks(page: Page, name: str, width: int) -> None:
    capture(page, name, width)
    gates(page, name, "/projects", width)


# --- part 0: the review fixes ------------------------------------------------------------------


@pytest.mark.parametrize("width", [1280, 375])  # the 375 run checks the phone card rows
def test_a_list_with_a_parent_crumb_names_itself_once(page, live_server, world, width):
    authenticate(page, live_server, world.users["administrator"])
    for name, route in (
        ("discovery", "/discovery"),
        ("environments", "/environments"),
        ("projects", "/projects"),
        ("servers", "/hosts"),
        ("operations", "/operations"),
    ):
        go(page, live_server, route, width)
        gates(page, name, route, width)  # the repeat gate fails first on a title that is a crumb
        assert page.locator("main h1").count() == 1, route
        assert page.locator("nav[aria-label=Breadcrumb] [aria-current=page]").count() == 0, route
    go(page, live_server, "/discovery", width)
    crumbs = page.get_by_role("navigation", name="Breadcrumb")
    expect(crumbs.get_by_role("link", name="Servers", exact=True)).to_be_visible()
    expect(crumbs).not_to_contain_text("Discovery")
    expect(page.get_by_role("heading", name="Discovery", exact=True)).to_be_visible()
    capture(page, "discovery-list", width)
    # at 375 a card leaves out a labelled row with nothing in it
    labels = page.locator(".phone-label:visible").all_inner_texts()
    if width == 375:
        assert "Looks like" in labels
        empty = page.evaluate("""() => [...document.querySelectorAll('.phone-label')]
          .filter(l => l.offsetParent && !l.parentElement.textContent.replace(l.textContent, '')
            .trim()).map(l => l.textContent)""")
        assert empty == []


@pytest.mark.parametrize("width", WIDTHS)
def test_an_environment_named_production_says_production_once_per_place(
    page, live_server, world, width
):
    project = Project.objects.create(name="Gamma ERP", client=world.found.acme)
    env = Environment.objects.create(
        project=project, client=world.found.acme, name="Production", kind="production"
    )
    authenticate(page, live_server, world.users["administrator"])
    go(page, live_server, f"/projects/{project.pk}?view=workspace&child={env.pk}", width)
    capture(page, "landing", width)
    gates(page, "environment", "/projects", width)
    article = page.locator("main article").first  # the sheet; history entries follow it
    # no banner starting with the stage, and no stage badge repeating the title
    banner = article.locator("p").filter(has_text="Changes to this environment")
    expect(banner).to_have_text("Changes to this environment affect live work.")
    # the title, and the Environment type field in the sheet's group (owner, 4 November)
    expect(article.get_by_text("Production", exact=True)).to_have_count(2)
    places = page.evaluate("""() => ({
      pane: (document.querySelector('aside[aria-label="Workspace items"]')
        .innerText.match(/\\bProduction\\b/g) || []).length,
      main: (document.querySelector('main').innerText
        .match(/\\bProduction\\b/g) || []).length })""")
    # the pane's group heading and its item, the breadcrumb, the card title and the Environment
    # type field (owner, 4 November): five, not seven
    assert places["pane"] == 2 and places["main"] <= 5, places


@pytest.mark.parametrize("width", WIDTHS)
def test_the_runtime_line_says_what_is_known(page, live_server, world, width):
    authenticate(page, live_server, world.users["administrator"])
    go(page, live_server, f"/environments/{world.found.acme_prod.pk}", width)
    summary = page.locator("main article").first
    expect(summary).to_contain_text("odoo-shared")
    assert "unknown unknown" not in summary.inner_text().lower()
    expect(summary.get_by_text("No version yet")).to_be_visible()


# --- Add existing environment ------------------------------------------------------------------


@pytest.mark.parametrize("width", WIDTHS)
def test_adding_an_existing_environment_from_a_project(page, live_server, world, width):
    found = world.found
    authenticate(page, live_server, world.users["administrator"])
    box = open_dialog(page, live_server, found, width)
    expect(box.get_by_text("Project", exact=True)).to_have_count(0)  # its step is skipped
    step_checks(page, "add-existing-1-pick", width)
    forward = box.get_by_role("button", name="Next", exact=True)
    expect(forward).to_be_disabled()
    forward.focus()
    expect(box.get_by_text("Choose at least one found database.")).to_be_visible()
    search = box.get_by_role("searchbox", name="Search found databases")
    search.fill("alpha-host")  # by server
    expect(box.get_by_text("bulk_a")).to_be_visible()
    search.fill("bulk_a")
    expect(box.get_by_text("bulk_b")).to_have_count(0)
    box.get_by_text("bulk_a", exact=True).click()
    expect(box.get_by_role("checkbox", name=re.compile("^bulk_a"))).to_be_checked()
    step_checks(page, "add-existing-1-picked", width)
    box.get_by_role("button", name="Next", exact=True).click()
    # the environment step: a new one, named after the first database, not after its stage
    box.get_by_text("A new environment").click()
    expect(box.get_by_label("Environment name")).to_have_attribute(
        "placeholder", "Defaults to bulk_a"
    )
    choose(box, "Stage", "Development")
    step_checks(page, "add-existing-2-environment", width)
    box.get_by_role("button", name="Back", exact=True).click()  # straight back to the databases
    expect(box.get_by_role("checkbox", name=re.compile("^bulk_a"))).to_be_checked()
    box.get_by_role("button", name="Next", exact=True).click()
    box.get_by_role("button", name="Next", exact=True).click()
    expect(box.get_by_text("Acme ERP / bulk_a")).to_be_visible()
    step_checks(page, "add-existing-3-separation", width)
    box.get_by_role("button", name="Adopt", exact=True).click()
    page.wait_for_url("**/projects/*?view=workspace&child=*")
    settled(page)
    expect(page.get_by_role("dialog")).to_have_count(0)
    created = Environment.objects.get(name="bulk_a")
    assert (created.project_id, created.kind) == (found.acme_prod.project_id, "development")
    assert Resource.objects.get(name="bulk_a").environment_id == created.pk
    link = page.get_by_role("complementary", name="Workspace items").get_by_role(
        "link", name="bulk_a"
    )
    expect(link).to_have_attribute("aria-current", "page")
    capture(page, "add-existing-4-landed", width)


def test_adding_an_existing_environment_with_nothing_found_explains_and_links(
    page, live_server, world
):
    Resource.objects.filter(state="candidate").update(state="rejected")
    authenticate(page, live_server, world.users["administrator"])
    box = open_dialog(page, live_server, world.found)
    expect(box.get_by_text("No found database is waiting for adoption.")).to_be_visible()
    capture(page, "add-existing-nothing", 1280)
    box.get_by_role("link", name="Servers › Discovery").click()
    page.wait_for_url("**/discovery")


def test_only_whoever_may_adopt_is_offered_the_action(page, live_server, world):
    plain = User.objects.create(username="u5c3b-plain")
    Grant.objects.create(
        user=plain, role=Role.objects.get(key="functional_consultant"), client=world.found.acme
    )
    RoleCapability.objects.filter(
        role__key="functional_consultant", capability="adopt_inventory"
    ).update(level="none")
    authenticate(page, live_server, plain)
    go(page, live_server, f"/projects/{world.found.acme_prod.project_id}?view=workspace")
    expect(page.get_by_role("button", name="Add existing environment")).to_have_count(0)


@pytest.mark.parametrize("role", ["developer", "consultant"])
def test_a_scoped_adopter_sees_no_foreign_name_picking_or_previewing(
    page, live_server, world, role
):
    authenticate(page, live_server, world.users[role])
    box = open_dialog(page, live_server, world.found)
    box.get_by_role("searchbox", name="Search found databases").fill("mixed")
    expect(box.get_by_text("mixed_a", exact=True)).to_be_visible()
    expect(box.get_by_text("mixed_b")).to_have_count(0)
    box.get_by_text("mixed_a", exact=True).click()
    box.get_by_role("button", name="Next", exact=True).click()
    # an empty Select does not open: wait for the list
    expect(box.get_by_text("Loading environments…")).to_have_count(0)
    choose(box, "Environment", "Acme ERP / Production (production)")
    box.get_by_role("button", name="Next", exact=True).click()
    expect(box.get_by_text("Needs separation").first).to_be_visible()
    capture(page, f"add-existing-preview-{role}", 1280)
    assert [w for w in FOREIGN if w in page.content()] == []
    assert Resource.objects.get(name="mixed_a").state == "candidate"  # a preview adopts nothing


# --- the Operations tab ------------------------------------------------------------------------


@pytest.mark.parametrize("width", WIDTHS)
def test_the_operations_tab_of_an_environment_and_a_server(page, live_server, world, width):
    found = world.found
    authenticate(page, live_server, world.users["administrator"])
    go(page, live_server, f"/environments/{found.acme_prod.pk}", width)
    expect(page.get_by_role("link", name=re.compile(r"^\d+ Operations$"))).to_have_count(0)
    page.get_by_role("tab", name="Operations", exact=True).click()
    panel = page.get_by_role("tabpanel")
    items = panel.get_by_role("listitem")
    expect(items).to_have_count(1)  # this environment's operation, not Beta's
    expect(items.first.get_by_text("Waiting for approval").first).to_be_visible()
    expect(items.first.locator("time")).to_be_visible()
    capture(page, "operations-tab-environment", width)
    gates(page, "environment operations", "/environments", width)
    panel.get_by_role("link", name="View all", exact=True).click()
    page.wait_for_url(f"**/operations?environment={found.acme_prod.pk}")
    settled(page)
    expect(page.get_by_text("1–1 of 1", exact=True)).to_be_visible()
    go(page, live_server, f"/hosts/{found.host.pk}?view=workspace", width)
    page.get_by_role("tab", name="Operations", exact=True).click()
    expect(page.get_by_role("tabpanel").get_by_role("listitem")).to_have_count(1)
    expect(page.get_by_role("tabpanel").get_by_text("Succeeded").first).to_be_visible()
    capture(page, "operations-tab-server", width)
    gates(page, "server operations", "/hosts", width)
    page.get_by_role("tabpanel").get_by_role("link", name="View all", exact=True).click()
    page.wait_for_url(f"**/operations?host={found.host.pk}")


def test_a_scoped_person_sees_only_their_own_operations_in_the_tab(page, live_server, world):
    authenticate(page, live_server, world.users["developer"])
    go(page, live_server, f"/environments/{world.found.acme_prod.pk}")
    page.get_by_role("tab", name="Operations", exact=True).click()
    expect(page.get_by_role("tabpanel").get_by_role("listitem")).to_have_count(1)
    no_foreign(page, "developer")
    go(page, live_server, f"/hosts/{world.found.host.pk}?view=workspace")
    page.get_by_role("tab", name="Operations", exact=True).click()
    expect(page.get_by_role("tabpanel").get_by_role("link", name="View all")).to_be_visible()
    no_foreign(page, "developer")


# --- separation in Attention -------------------------------------------------------------------


@pytest.mark.parametrize("width", WIDTHS)
def test_a_separation_item_opens_the_server_workspace(page, live_server, world, width):
    found = world.found
    authenticate(page, live_server, world.users["administrator"])
    go(page, live_server, "/attention", width)
    row = page.get_by_role("row").filter(has_text="odoo-shared")
    expect(row).to_contain_text("Needs separation")
    expect(row).to_contain_text("Acme ERP / Production")
    expect(row).to_contain_text("Beta ERP / Production")
    capture(page, "attention-separation", width)
    gates(page, "attention", "/attention", width)
    row.get_by_role("link", name=re.compile("odoo-shared")).click()
    page.wait_for_url(f"**/hosts/{found.host.pk}?view=workspace&child={found.shared.pk}")
    settled(page)
    link = page.get_by_role("complementary", name="Workspace items").get_by_role(
        "link", name="odoo-shared"
    )
    expect(link).to_have_attribute("aria-current", "page")


def test_a_consultant_is_told_of_the_sharing_without_the_other_names(page, live_server, world):
    authenticate(page, live_server, world.users["consultant"])
    go(page, live_server, "/attention")
    row = page.get_by_role("row").filter(has_text="odoo-shared")
    expect(row).to_contain_text("Needs separation")
    expect(row).to_contain_text("Acme ERP / Production")
    expect(row).to_contain_text("shared with other environments")
    no_foreign(page, "consultant")
    capture(page, "attention-separation-consultant", 1280)


# --- the three-role journeys -------------------------------------------------------------------


@pytest.mark.parametrize("role", ["administrator", "developer", "consultant"])
@pytest.mark.parametrize("width", WIDTHS)
def test_the_journey_of_each_role(page, live_server, world, role, width):
    found = world.found
    authenticate(page, live_server, world.users[role])
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(live_server.url + "/projects")
    settled(page)
    allowed = routes_of(page, live_server)
    visits = [
        ("projects", "/projects"),
        ("project", f"/projects/{found.acme_prod.project_id}?view=workspace"),
        (
            "environment",
            f"/projects/{found.acme_prod.project_id}?view=workspace&child={found.acme_prod.pk}",
        ),
        ("attention", "/attention"),
        ("operations", "/operations"),
    ]
    if "/hosts" in allowed:
        visits += [
            ("servers", "/hosts"),
            ("server", f"/hosts/{found.host.pk}?view=workspace"),
            ("shared-runtime", f"/hosts/{found.host.pk}?view=workspace&child={found.shared.pk}"),
        ]
    if "/discovery" in allowed:
        visits.append(("discovery", "/discovery"))
    assert role == "administrator" or {"/hosts", "/discovery"} <= allowed
    for name, route in visits:
        go(page, live_server, route, width)
        no_foreign(page, role)
        gates(page, f"{role} {name}", route, width)
        capture(page, f"journey-{role}-{name}", width)
        if name == "shared-runtime":  # its members: a scoped person sees their own environment only
            members = page.locator("dt", has_text="Affected environments").locator(
                "xpath=following-sibling::dd[1]"
            )
            expect(members).to_contain_text("Acme ERP / Production")
            if role == "administrator":
                expect(members).to_contain_text("Beta ERP / Production")
    # global search
    go(page, live_server, "/projects", width)
    page.keyboard.press("Control+p")
    search = page.get_by_role("combobox", name=SEARCH)
    expect(search).to_be_focused()
    search.fill("Beta")
    page.wait_for_load_state("networkidle")
    if role == "administrator":
        expect(page.get_by_role("option", name=re.compile("Beta ERP")).first).to_be_visible()
    else:
        assert [w for w in FOREIGN if w in page.content()] == []
    capture(page, f"journey-{role}-search", width)
    page.keyboard.press("Escape")


@pytest.mark.parametrize("role", ["developer", "consultant"])
def test_a_scoped_role_is_told_nothing_of_the_other_client_anywhere(page, live_server, world, role):
    """The API answers the pages are built on: lists, details, search and Attention."""
    authenticate(page, live_server, world.users[role])
    found = world.found
    for route in (
        "/api/v1/models/tenancy.project/",
        "/api/v1/models/tenancy.environment/",
        "/api/v1/models/operations.operation/",
        "/api/v1/attention?page_size=100",
        "/api/v1/models/discovery.candidate/",
        "/api/v1/search?q=Beta",
        f"/api/v1/models/discovery.resource/{found.shared.pk}",
        f"/api/v1/models/discovery.resource/?host={found.host.pk}",
    ):
        body = page.request.get(live_server.url + route).text()
        assert [w for w in FOREIGN if w in body] == [], route
