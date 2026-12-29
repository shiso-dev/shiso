"""The top of every page: a list in one row, a record's name under its parent, both kept in view."""

import re
from typing import Any

import pytest
from playwright.sync_api import Page, expect

from base.tenancy.models import Environment, Project
from base.tests.outbox_helpers import committed
from monitoring.tests.channel_helpers import email_channel

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import browser_errors as browser_errors
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled, viewport_bounds
from .test_web_e2e import axe
from .test_web_e2e import page as page  # noqa: PLC0414

pytestmark = [pytest.mark.e2e, committed]

SEARCH = "Search projects, servers and everything else"


def open_page(page: Page, live_server: Any, ui_world: Any, path: str, width: int = 1440) -> None:
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.set_viewport_size({"width": width, "height": 800})
    page.goto(live_server.url + path)
    settled(page)


def box(locator: Any) -> dict[str, float]:
    b = locator.bounding_box()
    assert b, locator
    return {**b, "right": b["x"] + b["width"], "bottom": b["y"] + b["height"]}


# A link's line of letters: its box without the padding that only makes it easy to hit.
LETTERS = """a => { const r = a.getBoundingClientRect(), s = getComputedStyle(a);
  const x = r.x + parseFloat(s.paddingLeft), y = r.y + parseFloat(s.paddingTop);
  return { x, y, width: r.right - parseFloat(s.paddingRight) - x, height: r.bottom - y } }"""


def bar(page: Page) -> dict[str, dict[str, float]]:
    """The parts of a list's bar, from left to right."""
    region = page.get_by_role("region", name="List search and pages")
    parts = {
        "new": page.locator("#record-buttons button").first,
        "title": page.locator("main h1"),
        "search": region.locator("div:has(> #list-search)"),
        "pager": region.get_by_role("group", name="List pages"),
        "views": region.get_by_role("group", name="View"),
    }
    return {name: box(part) for name, part in parts.items() if part.count()}


def middle(b: dict[str, float]) -> float:
    return (b["y"] + b["bottom"]) / 2


def apart(parts: dict[str, dict[str, float]]) -> None:
    """No two parts lie over each other."""
    seen = list(parts.items())
    for i, (one, a) in enumerate(seen):
        for other, b in seen[i + 1 :]:
            over_x = min(a["right"], b["right"]) - max(a["x"], b["x"])
            over_y = min(a["bottom"], b["bottom"]) - max(a["y"], b["y"])
            assert over_x <= 0.5 or over_y <= 0.5, (one, a, other, b)


@pytest.mark.parametrize("width", [1800, 1440, 1280])
def test_a_list_has_one_row(page, live_server, ui_world, width):
    open_page(page, live_server, ui_world, "/projects?view=list", width)
    parts = bar(page)
    assert list(parts) == ["new", "title", "search", "pager", "views"]
    middles = [middle(b) for b in parts.values()]
    assert max(middles) - min(middles) < 2, parts
    order = list(parts.values())
    assert all(a["right"] <= b["x"] for a, b in zip(order, order[1:], strict=False)), parts
    frame = box(page.locator("[data-page-frame]"))
    search = parts["search"]
    assert abs((search["x"] + search["right"]) - (frame["x"] + frame["right"])) < 8  # centred
    assert abs(parts["views"]["right"] - frame["right"]) < 1
    # one row, so the table starts right below it
    assert box(page.get_by_role("grid"))["y"] - frame["y"] < 60
    expect(page.locator("#record-buttons button").first).to_have_text("New")
    axe(page)


@pytest.mark.parametrize("width", [1024, 800, 375, 320])
def test_a_narrow_bar_wraps_and_never_overlaps(page, live_server, ui_world, width):
    # a long title, chips in the search box, the pager and the view buttons
    route = "/projects?view=list&archived=1&group_by=client&search=a-long-word-that-is-searched-for"
    open_page(page, live_server, ui_world, route, width)
    page.locator("main h1").evaluate("e => e.textContent = 'Projects of every client we work for'")
    apart(bar(page))
    viewport_bounds(page, width)


def test_the_top_of_a_list_stays_in_view(page, live_server, ui_world):
    client = ui_world["prod"].client
    Project.objects.bulk_create(
        [Project(name=f"Project {index:02}", client=client) for index in range(40)]
    )
    open_page(page, live_server, ui_world, "/projects?view=list&page_size=50")
    rows = page.locator("tbody tr")
    expect(rows).to_have_count(42)
    rows.last.scroll_into_view_if_needed()
    page.evaluate("scrollTo(0, document.documentElement.scrollHeight)")
    page.wait_for_function("scrollY > 200")
    top = box(page.locator("header"))["bottom"]
    parts = bar(page)
    assert all(b["y"] >= top - 1 and b["bottom"] < 200 for b in parts.values()), parts
    heading = page.get_by_role("columnheader").first
    head = box(heading)
    assert head["y"] >= max(b["bottom"] for b in parts.values()) - 1 and head["bottom"] < 200
    # nothing shines through: the topmost element at each place belongs to the bar or the heading
    for selector, part in (("[data-page-frame]", parts["title"]), ("thead", head)):
        assert page.evaluate(
            "([x, y, s]) => Boolean(document.elementFromPoint(x, y)?.closest(s))",
            [part["x"] + 20, middle(part), selector],
        ), selector
    expect(page.get_by_role("button", name="Optional columns")).to_be_in_viewport()
    # a row reached by the keyboard is not hidden under them
    # into the grid at its first row, far down, then up again: every row on the way is in sight
    page.evaluate("scrollTo(0, 0)")
    rows.first.get_by_role("link").first.focus()
    for _ in range(30):
        page.keyboard.press("ArrowDown")
    page.wait_for_function("scrollY > 200")
    row = "(() => document.activeElement.closest('tbody tr')?.getBoundingClientRect())()"
    for step in range(29):
        page.keyboard.press("ArrowUp")
        focused = page.evaluate(row)
        assert focused and focused["top"] >= box(heading)["bottom"] - 1, (step, focused)
        assert focused["bottom"] <= 800, (step, focused)


def test_a_records_name_stands_under_its_parent(page, live_server, ui_world):
    open_page(page, live_server, ui_world, f"/operations/{ui_world['operations'][0].pk}")
    crumbs = page.get_by_role("navigation", name="Breadcrumb")
    parent = crumbs.get_by_role("link", name="Operations", exact=True)
    name = crumbs.locator("[aria-current=page]")
    letters = parent.evaluate(LETTERS)
    assert letters["y"] + letters["height"] <= box(name)["y"] + 1
    assert abs(letters["x"] - box(name)["x"]) < 1
    size = "e => getComputedStyle(e).fontSize"
    assert name.evaluate(size) == "16px" and parent.evaluate(size) == "13px"
    assert parent.evaluate("e => getComputedStyle(e).textDecorationLine") == "none"
    axe(page)


def test_older_steps_fold_into_dots_and_keep_the_way_back(page, live_server, ui_world):
    open_page(page, live_server, ui_world, "/projects?view=list")
    page.get_by_role("grid").get_by_role("link", name="Acme ERP", exact=True).click()
    page.wait_for_url("**/projects/*")
    settled(page)
    first = ui_world["envs"][0].name
    page.get_by_role("complementary", name="Workspace items").get_by_role(
        "link", name=re.compile(re.escape(first.split(" / ")[-1]))
    ).click()
    settled(page)
    page.get_by_role("tab", name="Operations", exact=True).click()
    page.get_by_role("tabpanel").get_by_role("link", name="View all").click()
    page.wait_for_url("**/operations?*")
    settled(page)
    page.get_by_role("grid").get_by_role("link").first.click()
    page.wait_for_url("**/operations/*")
    settled(page)
    crumbs = page.get_by_role("navigation", name="Breadcrumb")
    # only the step before is a link; the older ones are behind the dots, the oldest first
    assert crumbs.get_by_role("link").count() == 1
    crumbs.get_by_role("button", name="Earlier pages").click()
    older = page.get_by_role("menuitem")
    assert older.all_text_contents()[0] == "Projects"
    older.filter(has_text="Acme ERP").click()
    page.wait_for_url("**/projects/*")
    settled(page)
    expect(page.get_by_role("navigation", name="Breadcrumb").get_by_role("link")).to_have_text(
        ["Projects"]
    )


def test_the_pager_ends_at_one_place_and_titles_have_one_size(page, live_server, ui_world):
    ends, sizes = {}, {}
    project = ui_world["prod"].project.pk
    operation = ui_world["operations"][0].pk
    for path in ("/projects?view=list", "/operations?view=list"):
        open_page(page, live_server, ui_world, path, 1800)
        ends[path] = bar(page)["views"]["right"]
        sizes[path] = page.locator("main h1").evaluate("e => getComputedStyle(e).fontSize")
    for path in (f"/projects/{project}", f"/operations/{operation}"):
        page.goto(live_server.url + path.rsplit("/", 1)[0] + "?view=list")
        settled(page)
        page.get_by_role("grid").get_by_role("link").first.click()
        # an operation's number is a UUID, which may start with a letter
        page.wait_for_url(re.compile(path.rsplit("/", 1)[0] + r"/[0-9a-f-]+"))
        settled(page)
        ends[path] = box(page.locator("#record-pager button").last)["right"]
        name = page.get_by_role("navigation", name="Breadcrumb").locator("[aria-current=page]")
        sizes[path] = name.evaluate("e => getComputedStyle(e).fontSize")
    # a project has its side list: there the line ends with the sheet, not with the page
    beside = ends.pop(f"/projects/{project}")
    page.goto(live_server.url + "/projects?view=list")
    settled(page)
    page.get_by_role("grid").get_by_role("link").first.click()
    settled(page)
    assert (
        abs(
            beside
            - box(
                page.locator("[data-workspace-content] [data-record-sheet] > [class*=sheet]").first
            )["right"]
        )
        < 1
    )
    assert max(ends.values()) - min(ends.values()) < 1, ends
    assert set(sizes.values()) == {"16px"}, sizes


def test_the_header_search_is_a_button_on_a_wide_screen(page, live_server, ui_world):
    open_page(page, live_server, ui_world, "/projects?view=list")
    button = page.locator("header").get_by_role("button", name="Search", exact=True)
    field = page.get_by_role("combobox", name=SEARCH)
    expect(button).to_have_text(re.compile(r"Ctrl\s*K"))
    expect(field).to_have_count(0)
    button.click()
    expect(field).to_be_focused()
    # the answer itself may take long on a busy machine
    with page.expect_response(lambda r: "/api/v1/search?q=Beta" in r.url):
        field.fill("Beta")
    expect(page.get_by_role("option", name=re.compile("Beta ERP")).first).to_be_visible()
    axe(page)
    page.keyboard.press("Escape")
    expect(field).to_have_count(0)
    expect(button).to_be_focused()
    page.keyboard.press("Control+k")
    expect(field).to_be_focused()
    # a phone keeps the field: its header has a row for it
    page.keyboard.press("Escape")
    page.set_viewport_size({"width": 375, "height": 800})
    expect(field).to_be_visible()


def test_the_current_menu_is_a_soft_fill_and_the_header_has_no_shadow(page, live_server, ui_world):
    open_page(page, live_server, ui_world, "/projects?view=list")
    current = page.get_by_role("navigation", name="Main menu").get_by_role(
        "link", name="Projects", exact=True
    )
    shadow = "e => getComputedStyle(e).boxShadow"
    assert current.evaluate(shadow) == "none"
    assert current.evaluate("e => getComputedStyle(e).backgroundColor") != "rgba(0, 0, 0, 0)"
    assert page.locator("header").evaluate(shadow) == "none"


def test_the_gear_of_a_short_name_leaves_the_parent_link_easy_to_hit(page, live_server, ui_world):
    env = ui_world["prod"]
    # a parent wider than the name: a gear right after the name would sit under the parent's link
    Environment.objects.filter(pk=env.pk).update(name="bulk_a")
    path = f"/projects/{env.project_id}?view=workspace&child={env.pk}"
    open_page(page, live_server, ui_world, path)
    crumbs = page.get_by_role("navigation", name="Breadcrumb")
    expect(crumbs.locator("[aria-current=page]")).to_have_text("bulk_a")
    dots = crumbs.get_by_role("button", name="Earlier pages")
    expect(dots).to_be_visible()
    axe(page)
    page.set_viewport_size({"width": 375, "height": 800})
    box = dots.bounding_box()
    assert box["width"] >= 32 and box["height"] >= 24, box
    assert box["x"] >= 0 and page.evaluate("document.documentElement.scrollWidth") <= 375
    axe(page)


@pytest.mark.parametrize("width", [1280, 800])
def test_a_channel_with_a_short_name_keeps_its_parent_link_easy_to_hit(
    page, live_server, ui_world, width
):
    channel = email_channel(1, name="Ops")
    open_page(page, live_server, ui_world, f"/channels/{channel.pk}?view=form", width)
    expect(page.get_by_role("button", name="Record actions")).to_be_visible()
    axe(page)
