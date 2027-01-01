"""The page frame and the breadcrumb trail in a real browser."""

import re
from typing import Any

import pytest
from playwright.sync_api import Page, expect

from base.accounts.models import Grant, Role, User
from base.tenancy.models import Project
from base.tests.outbox_helpers import committed
from discovery.models import Resource
from discovery.tests.discovery_access_helpers import seed_resource
from fleet.tests.agents_helpers import make_host
from monitoring.tests.alerts_helpers import make_incident

from .test_frame_and_trail import reader
from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled
from .test_web_e2e import page as page  # noqa: PLC0414

pytestmark = [pytest.mark.e2e, committed]


def start(page: Page, live_server: Any, ui_world: Any, role: str = "administrator") -> None:
    page.set_viewport_size({"width": 1280, "height": 900})
    authenticate(page, live_server, ui_world["users"][role])


def go(page: Page, live_server: Any, path: str) -> None:
    page.goto(live_server.url + path)
    settled(page)


def consultant(ui_world: Any, **scope: Any) -> User:
    user = User.objects.create(username="frame-consultant")
    Grant.objects.create(
        user=user,
        role=Role.objects.get(key="functional_consultant"),
        **(scope or {"project": ui_world["prod"].project}),
    )
    return user


def crumbs(page: Page) -> list[str]:
    """Every name in the trail, the current page last; the oldest are behind "…" (0254)."""
    nav = page.get_by_role("navigation", name="Breadcrumb").first
    names: list[str] = []
    dots = nav.get_by_role("button", name="Earlier pages")
    if dots.count():
        dots.click()
        older = page.get_by_role("menuitem")
        older.first.wait_for()
        names = older.all_text_contents()
        page.keyboard.press("Escape")
        expect(older).to_have_count(0)
    names += nav.locator("li a, [aria-current=page]").all_text_contents()
    return [name.strip() for name in names if name.strip()]


def box(locator: Any) -> dict[str, float]:
    found: dict[str, float] | None = locator.bounding_box()
    assert found, locator
    return found


# A link's line of letters: its box without the padding that only makes it easy to hit.
LETTERS = """a => { const r = a.getBoundingClientRect(), s = getComputedStyle(a);
  const x = r.x + parseFloat(s.paddingLeft), y = r.y + parseFloat(s.paddingTop);
  return { x, y, width: r.right - parseFloat(s.paddingRight) - x, height: r.bottom - y } }"""


def frame_left(page: Page) -> float:
    return box(page.locator("[data-page-frame]"))["x"]


def pager(page: Page) -> Any:
    return page.get_by_role("group", name="Records in this list")


def crumb(page: Page, name: str) -> Any:
    return page.get_by_role("navigation", name="Breadcrumb").get_by_role("link", name=name)


# 1
def test_no_room_is_left_for_a_new_button_that_never_comes(page, live_server, ui_world):
    start(page, live_server, ui_world)
    for path in ("/projects/new", "/hosts/new", "/environments/new"):
        go(page, live_server, path)
        nav = page.get_by_role("navigation", name="Breadcrumb").first
        # New keeps the head of a saved record: the button is there, and the trail right after it
        new = box(page.get_by_role("button", name="New", exact=True))
        assert abs(new["x"] - frame_left(page)) < 1, path
        assert 0 <= box(nav)["x"] - (new["x"] + new["width"]) <= 12, path
    page.goto(live_server.url + "/projects/999999")
    expect(page.get_by_role("heading", name="Page not found")).to_be_visible(timeout=15000)
    nav = page.get_by_role("navigation", name="Breadcrumb").first
    assert abs(box(nav)["x"] - frame_left(page)) < 1
    page.context.clear_cookies()
    authenticate(page, live_server, reader(ui_world))
    for path in ("/projects", "/clients"):
        go(page, live_server, path)
        assert abs(box(page.locator("main h1"))["x"] - frame_left(page)) < 1, path


# 2
def test_returning_to_a_record_does_not_name_it_twice(page, live_server, ui_world):
    start(page, live_server, ui_world)
    prod = ui_world["prod"]
    go(page, live_server, "/environments")
    page.get_by_role("link", name=prod.name).first.click()
    settled(page)
    content = page.locator("[data-workspace-content]")
    content.get_by_role("article").get_by_role("link", name=prod.project.name).click()
    settled(page)
    names = crumbs(page)
    assert len(names) == len(set(names)), names
    page.get_by_role("complementary").get_by_role("link", name="Production").first.click()
    settled(page)
    names = crumbs(page)
    assert len(names) == len(set(names)), names


# 3
def test_attention_and_discovery_keep_their_trail_and_pager(page, live_server, ui_world):
    make_incident(environment=ui_world["prod"], subject="first item")
    make_incident(environment=ui_world["envs"][0], subject="second item")
    start(page, live_server, ui_world)
    go(page, live_server, "/attention")
    page.locator("main tbody tr a").first.click()
    page.wait_for_url(re.compile(r"/(incidents|operations|projects|hosts)/\d+"))
    settled(page)
    assert crumbs(page)[0] == "Attention", crumbs(page)
    expect(pager(page)).to_contain_text("1 /")
    page.get_by_role("button", name="Next record").click()
    expect(pager(page)).to_contain_text("2 /")
    settled(page)
    assert crumbs(page)[0] == "Attention" and len(crumbs(page)) == len(set(crumbs(page)))

    seed_resource(make_host("alpha-host"), "beta-service")
    go(page, live_server, "/discovery")
    page.locator("main tbody tr a").first.click()
    page.wait_for_url(re.compile(r"/hosts/\d+"))
    settled(page)
    assert "Discovery" in crumbs(page), crumbs(page)
    assert crumbs(page).index("Discovery") <= 1, crumbs(page)
    expect(pager(page)).to_contain_text("1 /")


# 4
def test_going_back_by_breadcrumb_brings_the_pager_back(page, live_server, ui_world):
    start(page, live_server, ui_world)
    go(page, live_server, "/operations")
    page.locator("main tbody tr a").first.click()
    settled(page)
    expect(pager(page)).to_contain_text("1 / 3")
    name = crumbs(page)[-1]
    page.locator("main").get_by_role("link", name="Acme ERP / Staging").first.click()
    settled(page)
    trail = crumbs(page)
    assert trail[0] == "Operations" and trail[-2] != name and name in trail, trail
    page.get_by_role("navigation", name="Breadcrumb").get_by_role(
        "button", name="Earlier pages"
    ).click()
    page.get_by_role("menuitem", name=name, exact=True).click()
    settled(page)
    expect(pager(page)).to_contain_text("1 / 3")


def test_a_link_back_to_an_environment_brings_its_pager_back(page, live_server, ui_world):
    start(page, live_server, ui_world)
    first = ui_world["envs"][0]
    go(page, live_server, "/environments")
    page.get_by_role("link", name=first.name, exact=True).click()
    settled(page)
    expect(pager(page)).to_contain_text("/ 30")
    before = pager(page).inner_text()
    page.get_by_role("tab", name="Operations").click()
    page.locator("main").get_by_role("link", name=re.compile("Echo")).first.click()
    settled(page)
    page.locator("main").get_by_role("link", name=first.name).first.click()
    settled(page)
    expect(pager(page)).to_have_text(before)
    names = crumbs(page)
    assert len(names) == len(set(names)), names


# 5
def test_an_environments_own_address_keeps_its_tab_inside_the_workspace(
    page, live_server, ui_world
):
    start(page, live_server, ui_world)
    go(page, live_server, f"/environments/{ui_world['prod'].pk}#tab=operations")
    expect(page).to_have_url(re.compile(r"/projects/\d+\?view=workspace&child=\d+#tab=operations$"))
    expect(page.get_by_role("tab", name="Operations")).to_have_attribute("aria-selected", "true")


def test_an_environment_has_one_layout_however_it_is_reached(page, live_server, ui_world):
    start(page, live_server, ui_world)
    prod = ui_world["prod"]
    inside = re.compile(rf"/projects/{prod.project_id}\?view=workspace&child={prod.pk}$")
    workspace = page.get_by_role("region", name=f"{prod.project.name} workspace")
    loads: list[str] = []
    page.on(
        "request",
        lambda request: (
            loads.append(request.url)
            if "/api/v1/models/tenancy.environment" in request.url
            else None
        ),
    )
    go(page, live_server, f"/environments/{prod.pk}")
    expect(page).to_have_url(inside)
    expect(workspace).to_be_visible()
    settled(page)
    seen = len(loads)
    page.wait_for_timeout(1500)
    assert len(loads) == seen, "the pane keeps reloading"
    names = crumbs(page)
    assert len(names) == len(set(names)), names
    page.go_back()
    expect(page).not_to_have_url(re.compile(r"/environments/\d+"))

    staging = ui_world["envs"][0]
    go(page, live_server, f"/operations/{ui_world['operations'][0].pk}")
    page.locator("main").get_by_role("link", name=staging.name).first.click()
    expect(page).to_have_url(re.compile(rf"/projects/\d+\?view=workspace&child={staging.pk}$"))
    settled(page)
    names = crumbs(page)
    assert len(names) == len(set(names)), names


def test_a_person_without_the_project_still_sees_the_environment(page, live_server, ui_world):
    start(page, live_server, ui_world)
    page.context.clear_cookies()
    prod = ui_world["prod"]
    authenticate(page, live_server, consultant(ui_world, environment=prod))
    # Every grant that shows an environment shows its project too, so the refusal is played here.
    refused: list[str] = []

    def refuse(route: Any) -> None:
        refused.append(route.request.url)
        route.fulfill(status=404, json={})

    page.route(re.compile(rf"/api/v1/.*project/{prod.project_id}(\?|$)"), refuse)
    page.goto(f"{live_server.url}/environments/{prod.pk}")
    page.wait_for_function(
        "name => document.querySelector('main')?.textContent.includes(name)", arg="Production"
    )
    expect(page.get_by_role("heading", name="Page not found")).to_have_count(0)
    assert refused
    expect(page).to_have_url(re.compile(rf"/environments/{prod.pk}$"))


# 6
def test_long_names_shrink_the_trail_before_it_drops_a_line(page, live_server, ui_world):
    start(page, live_server, ui_world)
    project = ui_world["prod"].project
    Project.objects.filter(pk=project.pk).update(name="A very long project name " * 4)
    prod = ui_world["prod"]
    type(prod).objects.filter(pk=prod.pk).update(name="An even longer environment name " * 3)
    go(page, live_server, "/environments")
    page.locator("main tbody tr a", has_text="An even longer").first.click()
    settled(page)
    new = box(page.locator("#record-create button"))
    nav = box(page.get_by_role("navigation", name="Breadcrumb").first)
    assert nav["y"] < new["y"] + new["height"] and nav["x"] > new["x"], (nav, new)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


# 7 and 9
def test_every_missing_page_is_the_same_one_inside_the_frame(page, live_server, ui_world):
    start(page, live_server, ui_world)
    seen: list[str] = []
    for path, heading, back in (
        ("/nothing-here", "Page not found", "/"),
        ("/projects/999999", "Page not found", "/projects"),
        ("/resources/999999", "Page not found", None),
        ("/resources/new", "Page not found", None),
        ("/roles/new", "New role", "/roles"),
    ):
        page.goto(live_server.url + path)
        expect(page.locator("main h1")).to_have_text(heading, timeout=15000)
        expect(page.locator("header")).to_be_visible()
        link = page.locator("main [data-not-found] a")
        expect(link).to_be_visible()
        if back:
            expect(link).to_have_attribute("href", back)
        seen.append(page.locator("main").inner_text())
    assert "role does not allow" not in seen[-1]
    assert "Cannot be created here" in seen[-1]
    page.locator("main [data-not-found] a").click()
    settled(page)
    expect(page).to_have_url(re.compile("/roles$"))


def test_a_refused_page_says_nothing_about_what_exists(page, live_server, ui_world):
    start(page, live_server, ui_world)
    page.context.clear_cookies()
    authenticate(page, live_server, consultant(ui_world))
    hidden = Project.objects.get(name="Beta ERP")

    def text(path: str) -> str:
        page.goto(live_server.url + path)
        expect(page.locator("main h1")).to_have_text("Page not found", timeout=15000)
        expect(page.locator("main [data-not-found] a")).to_be_visible()
        return str(page.locator("main").inner_text())

    assert text(f"/projects/{hidden.pk}") == text("/projects/999999")
    text("/design/components")
    assert "Components" not in page.locator("body").inner_text()
    for path in ("/access", "/settings"):
        response = page.goto(live_server.url + path)
        assert response and response.status == 404, path
        expect(page.locator("header")).to_be_visible()
        expect(page.locator("main h1")).to_have_text("Page not found", timeout=15000)


# 10
@pytest.mark.parametrize("name", ["List actions", "Record actions"])
def test_no_ring_is_drawn_round_a_whole_gear_menu(page, live_server, ui_world, name):
    record = f"/{ui_world['prod'].project_id}" if name == "Record actions" else ""
    start(page, live_server, ui_world)
    go(page, live_server, f"/projects{record}")
    gear = page.get_by_role("button", name=name)
    gear.click()
    menu = page.get_by_role("menu", name=name)
    expect(menu).to_be_visible()
    page.wait_for_timeout(300)
    assert menu.evaluate("m => getComputedStyle(m).outlineStyle") == "none"
    page.keyboard.press("Escape")
    expect(menu).to_have_count(0)
    expect(gear).to_be_focused()
    page.keyboard.press("Enter")
    items = page.get_by_role("menu", name=name).get_by_role("menuitem")
    expect(items.first).to_be_focused()
    if items.count() > 1:
        page.keyboard.press("ArrowDown")
        expect(items.nth(1)).to_be_focused()
    page.keyboard.press("Escape")
    expect(gear).to_be_focused()


def test_the_export_says_how_many_rows(page, live_server, ui_world):
    start(page, live_server, ui_world)
    go(page, live_server, "/projects")
    page.get_by_role("button", name="List actions").click()
    expect(page.get_by_role("menu", name="List actions")).to_contain_text("Up to 10,000 rows")


# 11
def test_a_parent_link_shares_the_title_row(page, live_server, ui_world):
    start(page, live_server, ui_world)
    seed_resource(make_host("alpha-host"), "beta-service")
    assert Resource.objects.exists()
    tops: dict[str, float] = {}
    for path, parent in (
        ("/projects", None),
        ("/environments", "Projects"),
        ("/discovery", None),
    ):
        if path == "/discovery":
            page.goto(live_server.url + path)
            settled(page)
        else:
            go(page, live_server, path)
        tops[path] = box(page.locator("main #record-bar"))["y"]
        if not parent:
            continue
        # the letters: the link reaches further up, so that it is easy to hit
        link = crumb(page, parent).evaluate(LETTERS)
        title = box(page.locator("main h1"))
        row = box(page.locator("#record-buttons").locator(".."))
        assert row["height"] <= 33, (path, row)
        assert link["y"] >= row["y"] - 0.5, path
        assert title["y"] + title["height"] <= row["y"] + row["height"] + 0.5, path
        assert link["y"] + link["height"] <= title["y"] + 0.5, path
        assert abs(link["x"] - title["x"]) < 1, path
        button = page.locator("#record-buttons button")
        if button.count():
            new = box(button)
            assert link["x"] > new["x"] + new["width"], path
    assert len(set(tops.values())) == 1, tops


def test_discovery_stands_beside_servers_not_under_it(page, live_server, ui_world):
    start(page, live_server, ui_world)
    go(page, live_server, "/hosts")
    page.get_by_role("navigation", name="Main menu").get_by_role("link", name="Discovery").click()
    expect(page.locator("main h1")).to_have_text("Discovery")
    settled(page)
    expect(crumb(page, "Servers")).to_have_count(0)


# 12
def test_a_settings_page_is_titled_by_its_tab_from_the_first_frame(page, live_server, ui_world):
    start(page, live_server, ui_world)
    held: list[Any] = []
    holding = {"now": False}
    page.route(
        "**/api/**",
        lambda route: held.append(route) if holding["now"] else route.continue_(),
    )
    for path, label in (("/roles", "Roles"), ("/access", "People and access")):
        holding["now"] = True
        page.goto(live_server.url + path, wait_until="domcontentloaded")
        expect(page.locator("main h1")).to_have_text(label)
        holding["now"] = False
        while held:
            held.pop().continue_()
        settled(page)
        expect(page.locator("main h1")).to_have_text(label)
        expect(page.get_by_role("tab", name=label, exact=True)).to_have_attribute(
            "aria-selected", "true"
        )
