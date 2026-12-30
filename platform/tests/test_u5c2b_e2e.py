"""U5c2b in the built browser app: equal buttons, workspace creation, project-first trails, the
server workspace, the sharing state on environment pages, and the landing after a first scan."""

import re
from pathlib import Path

import pytest
from playwright.sync_api import Locator, Page, expect

from base.accounts.models import Grant, Role, User
from base.tenancy.models import Client, Environment, Project
from base.tests.discovery_access_helpers import set_developer_level
from base.tests.invitations_grants_helpers import make_admin, make_user
from base.tests.model_urls import model_url
from base.tests.outbox_helpers import committed
from discovery.tests.u5c2b_helpers import Shared, scan_by
from fleet.operations.models import Operation
from fleet.tests.agents_helpers import make_host

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import browser_errors as browser_errors
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled, viewport_bounds
from .test_web_e2e import axe
from .test_web_e2e import page as page
from .ui_select import select_button

pytestmark = [pytest.mark.e2e, committed]
ARTIFACTS = Path(__file__).resolve().parents[2] / ".tmp/u5c2b"
WIDTHS = [1280]
GROUP_ORDER = ["Odoo services", "PostgreSQL", "Web proxy", "Found but not adopted"]
STAGES = ["Production", "Staging", "Development"]


@pytest.fixture
def shared() -> Shared:
    return Shared()


def capture(page: Page, name: str, width: int) -> None:
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    viewport_bounds(page, width)
    axe(page)
    page.screenshot(path=str(ARTIFACTS / f"{name}-{width}.png"), full_page=True)


def pane(page: Page) -> Locator:
    return page.get_by_role("complementary", name="Workspace items")


def pane_groups(page: Page) -> list[str]:
    texts = pane(page).locator("summary").all_text_contents()
    return [re.sub(r"\s*\(\d+\)$", "", t.strip()) for t in texts]


def consultant_of(client: Client) -> User:
    user = User.objects.create(username="u5c2b-consultant")
    Grant.objects.create(
        user=user, role=Role.objects.get(key="functional_consultant"), client=client
    )
    return user


# Part A


def test_new_in_a_project_workspace_creates_a_project(page, live_server, ui_world):
    project = ui_world["prod"].project
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/projects/{project.pk}?view=workspace")
    settled(page)
    page.get_by_role("button", name="New", exact=True).click()
    page.wait_for_url("**/projects/new")
    assert "environments" not in page.url


def test_project_workspace_shows_every_stage_with_a_plus_that_adds_one(page, live_server, ui_world):
    client = ui_world["prod"].client
    project = Project.objects.create(name="Stages", client=client)
    Environment.objects.create(
        project=project, client=client, name="Stages / Production", kind="production"
    )
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/projects/{project.pk}?view=workspace")
    settled(page)
    assert pane_groups(page) == STAGES
    expect(pane(page).get_by_text("None yet")).to_have_count(2)
    for stage in ("production", "staging", "development"):
        add = pane(page).get_by_role("button", name=f"Add a {stage} environment", exact=True)
        expect(add).to_be_visible()
    capture(page, "project-stages", 1280)
    pane(page).get_by_role("button", name="Add a staging environment", exact=True).click()
    # The plus opens the environment's own form with the stage preset, not a dialog.
    page.wait_for_url("**/environments/new?**")
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(select_button(page, "Environment type")).to_contain_text("Staging")
    # A form for a record that is not saved yet has no latest operations to show.
    expect(page.get_by_text("Could not load the operations")).to_have_count(0)
    expect(page.locator("main").get_by_text("Operations", exact=True)).to_have_count(0)
    page.get_by_role("textbox", name="Name", exact=True).fill("Acme ERP / Staging new")
    page.get_by_role("button", name="Save changes", exact=True).click()
    page.wait_for_url("**/projects/*?view=workspace&child=*")
    created = Environment.objects.get(name="Acme ERP / Staging new")
    assert (created.project_id, created.kind) == (project.pk, "staging")
    link = pane(page).get_by_role("link", name=re.compile("Staging new"))
    expect(link).to_have_attribute("aria-current", "page")
    assert f"child={created.pk}" in page.url


def test_a_consultant_gets_a_plus_only_where_creating_is_allowed(page, live_server, ui_world):
    project = ui_world["prod"].project
    authenticate(page, live_server, consultant_of(project.client))
    page.goto(f"{live_server.url}/projects/{project.pk}?view=workspace")
    settled(page)
    allowed = page.evaluate(
        "fetch('/api/v1/views/tenancy.Environment').then(r => r.json()).then(v => v.create.allowed)"
    )
    adds = pane(page).get_by_role("button", name=re.compile("^Add a "))
    expect(adds).to_have_count(3 if allowed else 0)
    assert pane_groups(page) == STAGES


def test_an_environment_from_attention_opens_inside_its_project(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/attention")
    settled(page)
    # never checked: all of them are one line, which opens their list
    page.get_by_role("link", name=re.compile(r"^\d+ environments$")).click()
    page.wait_for_url(re.compile(r"/environments\?filter=not_checked"))
    settled(page)
    page.get_by_role("link", name="Acme ERP / Production").first.click()
    page.wait_for_url(re.compile(r"/projects/\d+\?view=workspace&child=\d+"))
    settled(page)
    crumbs = page.get_by_role("navigation", name="Breadcrumb")
    # The trail keeps the list the person came from.
    expect(crumbs.get_by_role("link")).to_have_text(["Acme ERP"])
    crumbs.get_by_role("button", name="Earlier pages").click()
    expect(page.get_by_role("menuitem")).to_have_text(["Attention", "Not checked yet"])
    page.keyboard.press("Escape")
    expect(pane(page)).to_be_visible()
    capture(page, "attention-to-workspace", 1280)


def test_the_environment_record_trail_is_project_first(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/environments/{ui_world['prod'].pk}")
    settled(page)
    crumbs = page.get_by_role("navigation", name="Breadcrumb")
    # the step before is the link; the list is behind the dots
    expect(crumbs.get_by_role("link")).to_have_text(["Acme ERP"])
    crumbs.get_by_role("button", name="Earlier pages").click()
    expect(page.get_by_role("menuitem")).to_have_text(["Projects"])
    page.keyboard.press("Escape")
    expect(page.get_by_role("menuitem")).to_have_count(0)
    crumbs.get_by_role("link", name="Acme ERP", exact=True).click()
    page.wait_for_url(re.compile(r"/projects/\d+"))
    expect(pane(page)).to_be_visible()


@pytest.mark.parametrize("width", WIDTHS)
def test_the_global_environments_list_has_a_way_back(page, live_server, ui_world, width):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"{live_server.url}/environments")
    settled(page)
    crumbs = page.get_by_role("navigation", name="Breadcrumb")
    expect(crumbs.get_by_role("link", name="Projects", exact=True)).to_be_visible()
    if width == 1280:
        menu = page.get_by_role("navigation", name="Main menu")
        link = menu.get_by_role("link", name="Projects", exact=True)
        expect(link).to_have_attribute("aria-current", "page")
    capture(page, "environments-list-trail", width)
    crumbs.get_by_role("link", name="Projects", exact=True).click()
    page.wait_for_url(re.compile(r"/projects($|\?)"))


# Part B


@pytest.mark.parametrize("width", WIDTHS)
def test_server_workspace_groups_order_isolation_and_members(page, live_server, shared, width):
    authenticate(page, live_server, make_admin("u5c2b-e2e-admin"))
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"{live_server.url}/hosts/{shared.site.host.pk}?view=workspace")
    settled(page)
    assert pane_groups(page) == GROUP_ORDER
    odoo = pane(page).locator("details").nth(0).locator("li a").all_text_contents()
    assert [t.strip() for t in odoo] == ["odoo-mixed", "odoo-own"], odoo  # problems first
    expect(pane(page).locator("details").nth(3)).to_contain_text("found_db")
    expect(pane(page).get_by_role("button", name=re.compile("^Add a "))).to_have_count(0)
    capture(page, "server-workspace", width)
    pane(page).get_by_role("link", name="odoo-mixed").click()
    settled(page)
    main = page.locator("main")
    expect(main).to_contain_text("Needs separation")
    expect(main).to_contain_text("Acme ERP / production")
    expect(main).to_contain_text("Beta ERP / production")
    member = main.get_by_role("link", name="Acme ERP / production")
    expect(member).to_have_attribute("href", re.compile(r"/projects/\d+\?view=workspace&child="))
    capture(page, "server-workspace-service", width)
    pane(page).get_by_role("link", name="odoo-own").click()
    settled(page)
    expect(main).to_contain_text("Own Odoo service")
    main.get_by_role("tab", name="Capabilities").click()
    expect(main.get_by_role("table", name="Capabilities")).to_be_visible()
    capture(page, "server-workspace-capabilities", width)


def test_the_environment_page_shows_the_sharing_state(page, live_server, shared):
    authenticate(page, live_server, make_admin("u5c2b-e2e-env"))
    base = f"{live_server.url}/projects/{shared.acme_project.pk}?view=workspace&child="
    page.goto(base + str(shared.acme_prod.pk))
    settled(page)
    main = page.locator("main")
    expect(main).to_contain_text("Needs separation")
    # "Runs on" and the summary's runtime both name it (decision 0127); either link will do.
    link = main.locator("a[href*='/hosts/']", has_text="odoo-mixed").first
    expect(link).to_have_attribute("href", re.compile(r"/hosts/\d+\?view=workspace&child="))
    capture(page, "environment-sharing", 1280)
    page.goto(base + str(shared.acme_stg.pk))
    settled(page)
    expect(page.locator("main")).to_contain_text("Own Odoo service")


@pytest.mark.parametrize("width", WIDTHS)
def test_a_scoped_developer_sees_no_foreign_environment_on_the_server_workspace(
    page, live_server, shared, width
):
    set_developer_level("all")
    developer = make_user("u5c2b-e2e-dev")
    Grant.objects.create(user=developer, role=Role.objects.get(key="developer"), client=shared.acme)
    authenticate(page, live_server, developer)
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"{live_server.url}/hosts/{shared.site.host.pk}?view=workspace")
    settled(page)
    body = page.locator("body")
    expect(body).not_to_contain_text("Beta")
    pane(page).get_by_role("link", name="odoo-mixed").click()
    settled(page)
    expect(page.locator("main")).to_contain_text("Acme ERP / production")
    expect(body).not_to_contain_text("Beta")
    capture(page, "server-workspace-developer", width)


def test_a_consultant_has_no_server_workspace_and_no_foreign_names(page, live_server, shared):
    authenticate(page, live_server, consultant_of(shared.acme))
    page.goto(live_server.url + "/attention")
    settled(page)
    host = shared.site.host.pk
    for path in (f"hosts/{host}", f"resources?host={host}", f"resources/{shared.mixed.pk}"):
        answer = page.request.get(f"{live_server.url}{model_url(path)}")
        if path.startswith("hosts"):
            assert answer.status in (403, 404), (path, answer.status)
        assert "Beta" not in answer.text()
    expect(page.locator("body")).not_to_contain_text("Beta")


def test_the_first_scan_lands_on_the_workspace_and_a_second_does_not(page, live_server, shared):
    admin = make_admin("u5c2b-e2e-landing")
    host = make_host("landing")
    authenticate(page, live_server, admin)
    page.goto(f"{live_server.url}/hosts/{host.pk}")
    settled(page)
    assert "view=workspace" not in page.url
    scan_by(host, admin)
    page.goto(f"{live_server.url}/hosts/{host.pk}")
    page.wait_for_url(re.compile(r"view=workspace"))
    settled(page)
    expect(pane(page)).to_be_visible()
    scan_by(host, admin)
    page.goto(f"{live_server.url}/hosts/{host.pk}")
    settled(page)
    assert "view=workspace" not in page.url


@pytest.mark.parametrize("width", WIDTHS)
def test_an_empty_server_shows_its_form_and_four_empty_groups(page, live_server, width):
    authenticate(page, live_server, make_admin("u5c2b-e2e-empty"))
    page.set_viewport_size({"width": width, "height": 900})
    host = make_host("debian-manual", enrolled=True)
    page.goto(f"{live_server.url}/hosts/{host.pk}?view=workspace")
    settled(page)
    main, body = page.locator("main"), page.locator("body")
    assert pane_groups(page) == GROUP_ORDER
    expect(pane(page).get_by_text("None yet")).to_have_count(3)
    expect(pane(page).get_by_text("debian-manual")).to_have_count(0)
    expect(pane(page).get_by_role("heading")).to_have_count(0)
    expect(body).not_to_contain_text("Choose an item")
    expect(body).not_to_contain_text("No resources yet")
    expect(main.get_by_role("heading", name="debian-manual", exact=True)).to_have_count(1)
    expect(main.get_by_role("button", name="Edit", exact=True)).to_be_visible()
    expect(main.get_by_role("button", name="Record actions")).to_be_visible()
    crumbs = page.get_by_role("navigation", name="Breadcrumb")
    expect(crumbs).to_contain_text("Servers")
    expect(crumbs).to_contain_text("debian-manual")
    capture(page, "server-empty", width)
    expect(pane(page).get_by_text("Not scanned yet")).to_have_count(1)
    expect(pane(page).get_by_role("button")).to_have_count(0)
    scan = main.get_by_role("button", name="Scan this server", exact=True)
    expect(scan).to_have_attribute("data-kind", "primary")
    scan.click()
    toast = page.get_by_role("list", name="Notifications")
    expect(toast.get_by_text("Scan started.")).to_be_visible()
    expect(pane(page).get_by_text("Scan running…", exact=True)).to_be_visible()
    assert Operation.objects.filter(action_type="host.discover").count() == 1


def test_a_server_that_cannot_be_scanned_says_not_scanned_yet(page, live_server):
    authenticate(page, live_server, make_admin("u5c2b-e2e-pending"))
    host = make_host("pending-box")
    page.goto(f"{live_server.url}/hosts/{host.pk}?view=workspace")
    settled(page)
    expect(pane(page).get_by_text("Not scanned yet")).to_have_count(1)
    expect(pane(page).get_by_role("button")).to_have_count(0)
    expect(page.get_by_role("button", name="Scan this server")).to_have_count(0)
