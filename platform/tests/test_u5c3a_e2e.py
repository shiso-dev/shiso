"""U5c3a in the built browser app: Discovery under the Servers dropdown, the guided adoption of a
found runtime and of two databases, the separation check and its tick, what a consultant sees,
the long Found group's link and the scan that survives a reload (decision 0127)."""

import re
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Locator, Page, expect

from base.accounts.models import Grant, Role, RoleCapability, User
from base.tenancy.models import Client, Environment
from base.tests.outbox_helpers import committed
from discovery.derive import derive
from discovery.models import Resource
from discovery.tests.u5c1_isolation_helpers import K, R, Site
from fleet.operations.models import Operation, OperationTarget
from fleet.tests.agents_helpers import make_agent, make_host
from fleet.tests.operations_helpers import set_state

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import browser_errors as browser_errors
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled, ui_gates, viewport_bounds
from .test_web_e2e import axe
from .test_web_e2e import page as page
from .ui_select import choose, select_button  # noqa: F401

pytestmark = [pytest.mark.e2e, committed]
ARTIFACTS = Path(__file__).resolve().parents[2] / ".tmp/u5c3a"
WIDTHS = [1280, 375]


class Found:
    """One live server with a found Odoo service (its database, filestore and PostgreSQL
    server), two loose found databases, a service that two clients' databases share, and spare
    findings so the Found group is long."""

    def __init__(self) -> None:
        self.host = make_host("alpha-host")
        make_agent(host=self.host)
        self.site = site = Site(self.host)
        self.acme = Client.objects.get(slug="u4a-acme")
        self.beta = Client.objects.get(slug="u4a-beta")
        self.acme_prod = Environment.objects.get(name="Acme ERP / Production")
        self.beta_prod = Environment.objects.get(name="Beta ERP / Production")
        pg = site.add(K.POSTGRES_SERVER, "pg-gamma", state="candidate")
        self.gamma_db = site.database("gamma_prod", None, pg, state="candidate")
        filestore = site.add(K.FILESTORE, "/srv/odoo/filestore/gamma_prod", state="candidate")
        site.link(R.STORED_IN, self.gamma_db, filestore)
        self.gamma = site.add(K.RUNTIME, "odoo-gamma", state="candidate")
        site.link(R.SERVES, self.gamma, self.gamma_db)
        site.link(R.USES_SERVER, self.gamma, pg)
        self.bulk = [site.database(name, None, state="candidate") for name in ("bulk_a", "bulk_b")]
        self.acme_live = site.database("acme_live", self.acme_prod)
        self.beta_cand = site.database("beta_cand", None, state="candidate")
        self.shared = site.runtime("odoo-shared", self.acme_live, self.beta_cand)
        for number in range(3):
            site.database(f"spare_{number}", None, state="candidate")
        derive(site.scan, Resource.objects.filter(host=self.host))


@pytest.fixture
def found(ui_world) -> Found:
    return Found()


def capture(page: Page, name: str, width: int) -> None:
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    viewport_bounds(page, width)
    axe(page)
    page.screenshot(path=str(ARTIFACTS / f"{name}-{width}.png"), full_page=True)


def gates(page: Page, name: str, route: str, width: int) -> None:
    failures: list[str] = []
    ui_gates(page, name, route, width, failures)
    assert failures == [], "\n".join(failures)


def open_discovery(page: Page, live_server: Any) -> None:
    page.goto(f"{live_server.url}/projects")
    settled(page)
    page.get_by_role("button", name="Projects: switch app", exact=True).click()
    page.get_by_role("menuitem", name="Servers", exact=True).click()
    page.wait_for_url("**/hosts**")
    settled(page)
    # A phone lists the app's entries under its name; the desktop has them in the header.
    phone = (page.viewport_size or {"width": 1280})["width"] < 720
    here = page.get_by_role("button", name="Servers: switch app", exact=True)
    entry = page.get_by_role("navigation", name="Main menu").get_by_role("link", name="Discovery")
    if phone:
        here.click()
        page.get_by_role("menuitem", name="Discovery", exact=True).click()
    else:
        entry.click()
    page.wait_for_url("**/discovery**")
    settled(page)
    expect(here if phone else entry).to_have_attribute("aria-current", "page")


def tick(page: Page, name: str) -> Locator:
    row = page.get_by_role("row").filter(has_text=name)
    row.locator("label").first.click()  # the visible box; the real input is hidden
    expect(row.get_by_role("checkbox")).to_be_checked()
    return row


def dialog(page: Page) -> Locator:
    return page.get_by_role("dialog", name="Adopt found items")


def pick(page: Page, label: str, query: str, option: str) -> None:
    page.get_by_role("combobox", name=label, exact=True).fill(query)
    page.get_by_role("option", name=option).click()


def step_checks(page: Page, name: str, width: int) -> None:
    capture(page, name, width)
    gates(page, name, "/discovery", width)


def finish(page: Page) -> None:
    """Adopt on the last step, then stay on the project workspace the dialog opens."""
    page.get_by_role("button", name="Adopt", exact=True).click()
    page.wait_for_url("**/projects/*?view=workspace&child=*")
    settled(page)
    expect(page.get_by_role("dialog")).to_have_count(0)


def environment_selected(page: Page, name: str) -> None:
    link = page.get_by_role("complementary", name="Workspace items").get_by_role(
        "link", name=re.compile(name)
    )
    expect(link).to_have_attribute("aria-current", "page")


# --- the guided flow ---------------------------------------------------------------------------


def test_adopting_a_found_runtime_with_a_new_project_and_environment(
    page, live_server, found, ui_world, browser_errors
):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.set_viewport_size({"width": 1280, "height": 900})
    open_discovery(page, live_server)
    menu = page.get_by_role("navigation", name="Main menu")
    expect(menu.get_by_role("link", name="Servers", exact=True)).to_be_visible()
    capture(page, "discovery-list", 1280)
    gates(page, "discovery list", "/discovery", 1280)
    # Smart rows: the Odoo service and what it looks like; adopted items are not in the list.
    expect(page.get_by_role("row").filter(has_text="odoo-gamma")).to_contain_text("1 database")
    assert page.get_by_role("row").filter(has_text="acme_live").count() == 0
    tick(page, "odoo-gamma")
    expect(page.get_by_role("status").filter(has_text="1 selected")).to_be_visible()
    page.get_by_role("button", name="Adopt…", exact=True).click()
    box = dialog(page)
    expect(box).to_be_visible()
    # Step one: the service, with its database and filestore pre-checked.
    expect(box.get_by_role("checkbox", name=re.compile("^gamma_prod Database"))).to_be_checked()
    expect(box.get_by_role("checkbox", name=re.compile("filestore"))).to_be_checked()
    step_checks(page, "step-1-found", 1280)
    box.get_by_role("button", name="Next", exact=True).click()
    # Step two: a new project; the name is needed before moving on.
    box.get_by_text("A new project").click()
    box.get_by_role("button", name="Next", exact=True).click()
    expect(box.get_by_text("Name the new project.")).to_be_visible()
    box.get_by_label("Project name").fill("Gamma ERP")
    pick(page, "Client", "Acme", "Acme Trading")
    step_checks(page, "step-2-project", 1280)
    box.get_by_role("button", name="Next", exact=True).click()
    # Step three: a new environment, whose stage is chosen (nothing is guessed).
    expect(select_button(box, "Stage")).to_contain_text("Choose a stage")
    # The name defaults to the first database's name, not to the stage (decision 0128).
    expect(box.get_by_label("Environment name")).to_have_attribute(
        "placeholder", "Defaults to gamma_prod"
    )
    box.get_by_role("button", name="Next", exact=True).click()
    expect(box.get_by_text("Choose a stage.")).to_be_visible()
    choose(box, "Stage", "Production")
    step_checks(page, "step-3-environment", 1280)
    box.get_by_role("button", name="Next", exact=True).click()
    # Step four: the separation check, with the project and environment named.
    expect(box.get_by_text("Gamma ERP / gamma_prod")).to_be_visible()
    expect(box.get_by_text("which is created with them")).to_be_visible()
    step_checks(page, "step-4-separation", 1280)
    assert not Resource.objects.filter(state="adopted", name="odoo-gamma").exists()
    finish(page)
    capture(page, "landing", 1280)
    environment_selected(page, "gamma_prod")
    assert Resource.objects.get(name="odoo-gamma").state == "adopted"
    created = Environment.objects.get(project__name="Gamma ERP")
    assert (created.name, created.kind, created.client_id) == (
        "gamma_prod",
        "production",
        found.acme.pk,
    )
    assert Resource.objects.get(name="gamma_prod").environment_id == created.pk
    assert f"child={created.pk}" in page.url


def test_the_steps_fit_a_phone_and_the_dialog_asks_before_discarding(
    page, live_server, found, ui_world, browser_errors
):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.set_viewport_size({"width": 375, "height": 800})
    open_discovery(page, live_server)
    capture(page, "discovery-list", 375)
    gates(page, "discovery list", "/discovery", 375)
    tick(page, "odoo-gamma")
    page.get_by_role("button", name="Adopt…", exact=True).click()
    box = dialog(page)
    step_checks(page, "step-1-found", 375)
    box.get_by_role("button", name="Next", exact=True).click()
    box.get_by_text("A new project").click()
    box.get_by_label("Project name").fill("Phone ERP")
    pick(page, "Client", "Acme", "Acme Trading")
    step_checks(page, "step-2-project", 375)
    box.get_by_role("button", name="Next", exact=True).click()
    choose(box, "Stage", "Staging")
    step_checks(page, "step-3-environment", 375)
    box.get_by_role("button", name="Next", exact=True).click()
    expect(box.get_by_text("Phone ERP / gamma_prod")).to_be_visible()
    step_checks(page, "step-4-separation", 375)
    # Back keeps what was typed; Escape with changes asks first, and stays when declined.
    box.get_by_role("button", name="Back", exact=True).click()
    expect(select_button(box, "Stage")).to_contain_text("Staging")
    answers: list[str] = []

    def decline(prompt: Any) -> None:
        answers.append(prompt.message)
        prompt.dismiss()

    page.once("dialog", decline)
    page.keyboard.press("Escape")
    expect(box).to_be_visible()
    assert answers == ["Discard your unsaved changes?"]
    page.once("dialog", lambda d: d.accept())
    box.get_by_role("button", name="Cancel", exact=True).click()
    expect(box).to_have_count(0)
    assert Resource.objects.get(name="odoo-gamma").state == "candidate"
    assert not Environment.objects.filter(project__name="Phone ERP").exists()


def test_two_databases_are_adopted_together_into_an_existing_environment(
    page, live_server, found, ui_world, browser_errors
):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    open_discovery(page, live_server)
    for database in found.bulk:
        tick(page, database.name)
    expect(page.get_by_role("status").filter(has_text="2 selected")).to_be_visible()
    page.get_by_role("button", name="Adopt…", exact=True).click()
    box = dialog(page)
    box.get_by_role("button", name="Next", exact=True).click()
    pick(page, "Project", "Acme", "Acme ERP")
    box.get_by_role("button", name="Next", exact=True).click()
    # an empty Select does not open: wait for the list
    expect(box.get_by_text("Loading environments…")).to_have_count(0)
    choose(box, "Environment", "Acme ERP / Production (production)")
    box.get_by_role("button", name="Next", exact=True).click()
    expect(box.get_by_text("Acme ERP / Production")).to_be_visible()
    capture(page, "bulk-separation", 1280)
    finish(page)
    environment_selected(page, "Production")
    assert {Resource.objects.get(name=d.name).environment_id for d in found.bulk} == {
        found.acme_prod.pk
    }
    assert Resource.objects.filter(name__in=["bulk_a", "bulk_b"], state="adopted").count() == 2


def test_a_cross_project_layout_says_needs_separation_and_needs_the_tick(
    page, live_server, found, ui_world, browser_errors
):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    open_discovery(page, live_server)
    tick(page, "beta_cand")
    page.get_by_role("button", name="Adopt…", exact=True).click()
    box = dialog(page)
    box.get_by_role("button", name="Next", exact=True).click()
    pick(page, "Project", "Beta", "Beta ERP")
    box.get_by_role("button", name="Next", exact=True).click()
    # an empty Select does not open: wait for the list
    expect(box.get_by_text("Loading environments…")).to_have_count(0)
    choose(box, "Environment", "Beta ERP / Production (production)")
    box.get_by_role("button", name="Next", exact=True).click()
    expect(box.get_by_text("Needs separation").first).to_be_visible()
    expect(box.get_by_text("odoo-shared")).to_be_visible()
    adopt = box.get_by_role("button", name="Adopt", exact=True)
    expect(adopt).to_have_attribute("aria-disabled", "true")
    adopt.click(force=True)
    assert Resource.objects.get(name="beta_cand").state == "candidate"
    capture(page, "needs-separation", 1280)
    gates(page, "needs separation", "/discovery", 1280)
    box.get_by_text("I understand this layout needs separation").click()
    expect(adopt).to_have_attribute("aria-disabled", "false")
    finish(page)
    assert Resource.objects.get(name="beta_cand").environment_id == found.beta_prod.pk


def test_a_consultant_sees_no_foreign_names(page, live_server, found, ui_world, browser_errors):
    for capability, level in (("discover_hosts", "all"), ("adopt_inventory", "assigned")):
        RoleCapability.objects.filter(
            role__key="functional_consultant", capability=capability
        ).update(level=level)
    user = User.objects.create(username="u5c3a-consultant")
    Grant.objects.create(
        user=user, role=Role.objects.get(key="functional_consultant"), client=found.beta
    )
    authenticate(page, live_server, user)
    open_discovery(page, live_server)
    tick(page, "beta_cand")
    page.get_by_role("button", name="Adopt…", exact=True).click()
    box = dialog(page)
    box.get_by_role("button", name="Next", exact=True).click()
    # Only existing projects of their own client; creating one is not offered.
    expect(box.get_by_role("radio", name="A new project")).to_have_count(0)

    # a slow environment list: the Select does not open while it is empty, so the test waits for it
    def slow(route):
        page.wait_for_timeout(1500)
        route.continue_()

    page.route("**/api/v1/models/tenancy.environment/?*", slow)
    pick(page, "Project", "ERP", "Beta ERP")
    box.get_by_role("button", name="Next", exact=True).click()
    # an empty Select does not open: wait for the list
    expect(box.get_by_text("Loading environments…")).to_have_count(0)
    choose(box, "Environment", "Beta ERP / Production (production)")
    box.get_by_role("button", name="Next", exact=True).click()
    expect(box.get_by_text("Needs separation").first).to_be_visible()
    shown = box.inner_text()
    for foreign in ("Acme", "acme_live"):
        assert foreign not in shown
    capture(page, "consultant-separation", 1280)
    assert "Acme" not in page.locator("main").inner_text()


# --- the Found group and the scan ----------------------------------------------------------


def test_a_long_found_group_links_to_discovery_filtered_by_its_server(
    page, live_server, found, ui_world, browser_errors
):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    other = make_host("beta-host")
    page.goto(f"{live_server.url}/hosts/{found.host.pk}?view=workspace")
    settled(page)
    group = page.get_by_role("complementary", name="Workspace items")
    link = group.get_by_role("link", name=re.compile(r"^View all \d+$"))
    expect(link).to_be_visible()
    # Eight items, then the link with the count, not the whole list (decision 0128).
    found_group = group.locator("details").filter(has_text="Found but not adopted")
    expect(found_group.get_by_role("listitem")).to_have_count(8)
    capture(page, "workspace-found-link", 1280)
    gates(page, "workspace", "/hosts/1?view=workspace", 1280)
    link.click()
    page.wait_for_url(f"**/discovery?host={found.host.pk}")
    settled(page)
    expect(page.get_by_role("row").filter(has_text="odoo-gamma")).to_be_visible()
    page.goto(f"{live_server.url}/hosts/{other.pk}?view=workspace")
    settled(page)
    expect(page.get_by_role("link", name=re.compile(r"^View all \d+$"))).to_have_count(0)
    # An address of a resource opens its server workspace with it selected.
    page.goto(f"{live_server.url}/resources/{found.gamma.pk}")
    page.wait_for_url(f"**/hosts/{found.host.pk}?view=workspace&child={found.gamma.pk}")
    settled(page)
    expect(
        page.get_by_role("complementary", name="Workspace items").get_by_role(
            "link", name="odoo-gamma"
        )
    ).to_have_attribute("aria-current", "page")


def test_the_scan_stays_running_across_a_reload(page, live_server, ui_world, browser_errors):
    host = make_host("lonely-host")
    make_agent(host=host)
    operation = Operation.objects.create(
        principal=ui_world["users"]["administrator"],
        action_type="host.discover",
        action_version=1,
        idempotency_key="u5c3a-scan",
        request_hash="x",
        targets=[{"type": "host", "id": host.pk}],
        state="running",
    )
    OperationTarget.objects.create(operation=operation, target_host=host)
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/hosts/{host.pk}?view=workspace")
    settled(page)
    pane = page.get_by_role("complementary", name="Workspace items")
    expect(pane.get_by_text("Scan running…")).to_be_visible()
    expect(pane.get_by_role("button", name="Scan this server")).to_have_count(0)
    page.reload()
    settled(page)
    expect(pane.get_by_text("Scan running…")).to_be_visible()
    capture(page, "scan-running", 1280)
    set_state(Operation.objects.filter(pk=operation.pk), "succeeded")
    page.reload()
    settled(page)
    expect(pane.get_by_text("Scan running…")).to_have_count(0)
