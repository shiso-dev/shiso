"""The tab Settings of a record in a real browser: an own value and the way back, a value that
comes from a server, a refusal from another tab, New without the tab, and that nothing moves."""

from typing import Any

import pytest
from playwright.sync_api import expect

from base.accounts.models import Grant, Role
from base.configuration import services
from base.configuration.models import Setting, SettingValue
from base.configuration.values import forget
from base.tenancy.models import Client, Environment, Project
from base.tests.invitations_grants_helpers import make_admin, make_user
from base.tests.m02_world import ensure_roles
from base.tests.outbox_helpers import committed
from fleet.tests.agents_helpers import make_host

from .test_u4a_e2e import authenticate
from .test_web_e2e import page as page  # noqa: F401
from .ui_select import choose

pytestmark = [pytest.mark.e2e, committed]

UPLOAD = "Maximum upload speed of backups (KB/s)"
SIZE = "Maximum repository size (GB)"
TIMEOUT = "Fetch timeout (minutes)"
TIMEOUT_KEY = "source.longest_fetch_minutes"
SIZES = {1440: 900, 375: 800}


@pytest.fixture(autouse=True)
def _fresh_cache():
    forget()
    yield
    forget()


@pytest.fixture
def world(page, live_server):  # noqa: F811
    ensure_roles()
    admin = make_admin("tab-e2e")
    client = Client.objects.create(name="Acme Trading", slug="acme")
    project = Project.objects.create(client=client, name="Warehouse rollout")
    env = Environment.objects.create(
        project=project, client=client, name="Warehouse / Production", kind="production"
    )
    authenticate(page, live_server, admin)

    def go(address: str, width: int = 1440) -> Any:
        page.set_viewport_size({"width": width, "height": SIZES[width]})
        page.goto(f"{live_server.url}{address}")
        return page

    return {"admin": admin, "client": client, "project": project, "env": env, "go": go}


def panel(page) -> Any:  # noqa: F811
    return page.get_by_role("tabpanel")


def box(page, label: str) -> Any:  # noqa: F811
    return page.get_by_role("textbox", name=label, exact=True)


def press(page, name: str) -> None:  # noqa: F811
    page.get_by_role("button", name=name, exact=True).click()


def save(page) -> None:  # noqa: F811
    """Save, and wait for the reading form: the lines below a field stand while editing too."""
    press(page, "Save changes")
    expect(page.get_by_role("button", name="Edit", exact=True)).to_be_visible()


def set_value(world, key: str, record: Any, raw: str) -> None:
    services.change_own(world["admin"], Setting.objects.get(key=key), record, raw)


def place(locator) -> tuple[int, ...]:
    """Where it stands on the record's sheet, so that a scrolled page changes nothing."""
    x, y, width, height = locator.evaluate(
        """e => {
            const sheet = e.closest("[data-record-sheet]").getBoundingClientRect();
            const box = e.getBoundingClientRect();
            return [box.x - sheet.x, box.y - sheet.y, box.width, box.height];
        }"""
    )
    return round(x), round(y), round(width), round(height)


@pytest.mark.parametrize("width", SIZES)
def test_a_longer_fetch_timeout_for_one_project_and_back(page, world, width):  # noqa: F811
    project = world["project"]
    world["go"](f"/projects/{project.pk}#tab=settings", width)
    expect(panel(page)).to_contain_text("or from the record named below them")
    press(page, "Edit")
    expect(box(page, TIMEOUT)).to_have_attribute("placeholder", "30")
    expect(box(page, UPLOAD)).to_have_attribute("placeholder", "No limit")
    box(page, TIMEOUT).fill("90")
    save(page)
    expect(panel(page)).to_contain_text("Inherited: 30")
    assert SettingValue.objects.get().value == "90"
    press(page, "Edit")
    box(page, TIMEOUT).fill("")
    save(page)
    expect(panel(page)).not_to_contain_text("Inherited:")
    expect(panel(page).get_by_text("30", exact=True)).to_be_visible()
    assert not SettingValue.objects.exists()


def test_an_inherited_value_is_grey_and_an_own_one_is_not(page, world):  # noqa: F811
    set_value(world, TIMEOUT_KEY, world["project"], "90")
    world["go"](f"/projects/{world['project'].pk}#tab=settings")
    colour = "e => getComputedStyle(e).color"
    own = panel(page).get_by_text("90", exact=True).evaluate(colour)
    inherited = panel(page).get_by_text("No limit", exact=True).evaluate(colour)
    assert own != inherited


def test_a_value_outside_a_narrowed_range_is_shown_with_its_reason(page, world):  # noqa: F811
    set_value(world, TIMEOUT_KEY, world["project"], "900")
    Setting.objects.filter(key=TIMEOUT_KEY).update(ceiling=100)
    forget()
    world["go"](f"/projects/{world['project'].pk}#tab=settings")
    expect(panel(page)).to_contain_text("900")
    expect(panel(page)).to_contain_text("must be at most 100")
    press(page, "Edit")
    box(page, TIMEOUT).fill("")
    save(page)
    expect(panel(page)).not_to_contain_text("must be at most 100")
    assert not SettingValue.objects.exists()


def test_an_environment_takes_the_value_of_its_server(page, world, monkeypatch):  # noqa: F811
    server = make_host(name="web-03")
    monkeypatch.setattr(
        Environment,
        "setting_servers",
        classmethod(lambda cls: {"backup.upload_limit": lambda environment: server}),
    )
    set_value(world, "backup.upload_limit", world["client"], "2000")
    set_value(world, "backup.upload_limit", server, "10000")
    world["go"](f"/environments/{world['env'].pk}#tab=settings")
    expect(panel(page)).to_contain_text("10,000")
    source = panel(page).get_by_role("link", name="web-03", exact=True)
    source.click()
    expect(page.get_by_role("tab", name="Settings")).to_have_attribute("aria-selected", "true")
    expect(panel(page)).to_contain_text("10,000")


@pytest.mark.parametrize("width", SIZES)
def test_a_refusal_from_another_tab_opens_the_tab_settings(page, world, width):  # noqa: F811
    project = world["project"]
    world["go"](f"/projects/{project.pk}#tab=settings", width)
    press(page, "Edit")
    box(page, TIMEOUT).fill("-5")
    page.get_by_role("tab", name="Environments").click()
    press(page, "Save changes")
    expect(page.get_by_role("tab", name="Settings")).to_have_attribute("aria-selected", "true")
    expect(box(page, TIMEOUT)).to_be_focused()
    expect(box(page, TIMEOUT)).to_be_in_viewport()
    assert not SettingValue.objects.exists()


@pytest.mark.parametrize("width", SIZES)
def test_opening_the_tab_typing_and_discarding_move_nothing(page, world, width):  # noqa: F811
    world["go"](f"/projects/{world['project'].pk}", width)
    tabs = page.get_by_role("tab")
    expect(tabs.last).to_have_text("Settings")
    before = [place(tabs.nth(i)) for i in range(tabs.count())]
    tabs.last.click()
    expect(panel(page)).to_contain_text(TIMEOUT)
    assert [place(tabs.nth(i)) for i in range(tabs.count())] == before
    names = [panel(page).get_by_text(label, exact=True) for label in (UPLOAD, SIZE, TIMEOUT)]
    reading = [place(each) for each in names]
    press(page, "Edit")
    expect(box(page, SIZE)).to_be_visible()
    assert [place(each) for each in names] == reading
    box(page, SIZE).fill("500")  # outside the suggested range: the amber line appears
    expect(panel(page).get_by_text("You can still save it.")).to_be_visible()
    assert [place(each) for each in names] == reading
    press(page, "Discard changes")
    expect(box(page, SIZE)).to_have_count(0)
    assert [place(each) for each in names] == reading
    wide = page.evaluate("document.documentElement.scrollWidth")
    assert wide <= width, "the page scrolls sideways"


@pytest.mark.parametrize("kind", ["client", "project", "environment"])
def test_a_new_record_has_no_tab_settings_and_is_saved(page, world, kind):  # noqa: F811
    # the chooser for the record above is filled from the address, as "New project" does
    address = {
        "client": "/clients/new",
        "project": "/projects/new",
        "environment": "/environments/new",
    }[kind]
    world["go"](address)
    name = page.get_by_role("textbox", name="Name", exact=True)
    name.fill(f"Brand new {kind}")
    if kind == "client":
        page.get_by_role("textbox", name="Short name").fill("brand-new")
    if kind != "client":
        above = "Client" if kind == "project" else "Project"
        page.get_by_role("combobox", name=above, exact=True).fill(
            "W" if above == "Project" else "A"
        )
        page.get_by_role("option").first.click()
    if kind == "environment":
        choose(page, "Environment type", "Staging")
    expect(page.get_by_role("tab", name="Settings")).to_have_count(0)
    press(page, "Save changes")
    expect(page.get_by_role("button", name="Edit", exact=True)).to_be_visible()
    assert not SettingValue.objects.exists()


def test_different_for_opens_the_tab_of_the_record_and_names_what_is_above(page, world):  # noqa: F811
    set_value(world, "backup.upload_limit", world["env"], "500")
    world["go"]("/settings/backups")
    line = page.get_by_role("listitem").filter(has_text="Warehouse / Production")
    expect(line).to_contain_text("Warehouse rollout")
    line.get_by_role("link", name="Warehouse / Production").click()
    expect(page.get_by_role("tab", name="Settings")).to_have_attribute("aria-selected", "true")
    expect(panel(page)).to_contain_text("500")


def test_a_developer_of_the_client_sees_no_tab(page, world, live_server):  # noqa: F811
    project = world["project"]
    world["go"](f"/projects/{project.pk}")
    expect(page.get_by_role("tab", name="Settings")).to_be_visible()  # the control
    developer = make_user("tab-developer")
    Grant.objects.create(
        user=developer, role=Role.objects.get(key="developer"), client=world["client"]
    )
    page.context.clear_cookies()
    authenticate(page, live_server, developer)
    page.goto("about:blank")  # a new hash alone would keep the administrator's page
    world["go"](f"/projects/{project.pk}#tab=settings")
    expect(page.get_by_role("heading", name="Warehouse rollout")).to_be_visible()
    expect(page.get_by_role("tab", name="Settings")).to_have_count(0)
    expect(page.get_by_text(TIMEOUT)).to_have_count(0)
