"""A page that is opened stands at its top, a page one goes back to stands where it was, and after
a new name the way back keeps it.

Alt+Left is the browser's own key and a headless browser has none: `back()` stands for it."""

import re
from collections.abc import Callable, Iterator
from typing import Any
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect

from base.accounts.models import User
from base.tenancy.models import Environment
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from base.tests.outbox_helpers import committed
from fleet.agents.models import Host
from monitoring.tests.alerts_helpers import make_incident

from .test_u4a_e2e import authenticate
from .test_web_e2e import page as page  # noqa: F401
from .ui_select import choose

pytestmark = [pytest.mark.e2e, committed]
SLOW = 20_000  # a busy PC
WIDE, PHONE = (1440, 700), (375, 812)
SIZES = pytest.mark.parametrize("size", [WIDE, PHONE], ids=["1440", "375"])

# Every page long enough to hold a scroll: else the browser itself puts a short page at its top.
# A constructed sheet, which the page's content security policy allows.
TALL = """() => {
  const sheet = new CSSStyleSheet();
  sheet.replaceSync('main { padding-bottom: 3000px !important }');
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
}"""
TITLE = "h1, nav[aria-label=Breadcrumb] [aria-current=page]"
# Where the page stands in the first frame that draws the new title.
FIRST_FRAME = """([selector, title]) => {
  delete window.__first;
  const look = () => {
    const head = [...document.querySelectorAll(selector)].find(e => e.textContent.trim() === title);
    if (head) window.__first = {y: window.scrollY, top: head.getBoundingClientRect().top};
    else requestAnimationFrame(look);
  };
  requestAnimationFrame(look);
}"""
NOW = """([selector, title]) => {
  const head = [...document.querySelectorAll(selector)].find(e => e.textContent.trim() === title);
  return {y: window.scrollY, top: head.getBoundingClientRect().top};
}"""
# What a link of the app does: a new entry of the router's history.
FOLLOW = """path => {
  const index = (history.state?.__TSR_index ?? 0) + 1;
  const key = Math.random().toString(36).slice(2); // the router keeps a place by this key
  history.pushState({__TSR_index: index, __TSR_key: key, key}, '', path);
}"""


@pytest.fixture
def opened(page: Any, live_server: Any, world: Any) -> Iterator[Callable[..., Any]]:  # noqa: F811
    """Signed in at `path`, on a PC or on a phone with touch."""
    ensure_roles()
    admin = make_admin("backname-admin")
    contexts: list[Any] = []

    def open_at(path: str, size: tuple[int, int] = WIDE, title: str | None = None) -> Any:
        if size == PHONE:
            contexts.append(
                page.context.browser.new_context(
                    viewport={"width": size[0], "height": size[1]}, has_touch=True, is_mobile=True
                )
            )
            tab = contexts[-1].new_page()
        else:
            tab = page
            tab.set_viewport_size({"width": size[0], "height": size[1]})
        authenticate(tab, live_server, admin)
        tab.goto(live_server.url + path)
        expect(tab.locator("main")).to_be_visible(timeout=SLOW)
        if title:
            shown(tab, title)
        tab.evaluate(TALL)
        return tab

    yield open_at
    for context in contexts:
        context.close()


def project(world: Any) -> str:  # noqa: F811
    return f"/projects/{world.a1.pk}?view=workspace"


def shown(page: Any, title: str) -> None:
    exact = re.compile(f"^{re.escape(title)}$")
    expect(page.locator(TITLE).filter(has_text=exact).first).to_be_attached(timeout=SLOW)


def frames(page: Any) -> None:
    page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")


def until(page: Any, holds: str, arg: Any = None) -> None:
    """Asks from outside: the page's CSP forbids the evaluation inside `wait_for_function`."""
    for _ in range(SLOW // 50):
        if page.evaluate(holds, arg):
            return
        page.wait_for_timeout(50)
    raise AssertionError(f"never so: {holds} {arg}; scrollY {page.evaluate('window.scrollY')}")


def y(page: Any) -> int:
    return int(round(page.evaluate("window.scrollY")))


def scroll(page: Any, to: int) -> None:
    page.evaluate(f"window.scrollTo(0, {to})")
    frames(page)  # the router reads the place from the scroll event
    assert y(page) == to


def press(page: Any, control: Any) -> None:
    """A mouse where the control stands: `click()` would first scroll it "into view" itself."""
    expect(control).to_be_visible(timeout=SLOW)
    box = control.bounding_box()
    page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)


def back(page: Any) -> None:
    page.evaluate("history.back()")


def trail_ends(page: Any, label: str) -> None:
    """The arriving page has written its trail."""
    until(page, "label => history.state?.breadcrumbs?.at(-1)?.label === label", label)


def opens_at_top(page: Any, title: str, open_it: Callable[[], None]) -> None:
    """The page `open_it` leads to is at its top from its first frame on."""
    assert y(page) > 100, "the page to leave is not scrolled"
    page.evaluate(FIRST_FRAME, [TITLE, title])
    open_it()
    until(page, "() => Boolean(window.__first)")
    first = page.evaluate("window.__first")
    trail_ends(page, title)
    page.wait_for_load_state("networkidle")
    frames(page)
    room = page.evaluate("document.documentElement.scrollHeight - window.innerHeight")
    assert room > 1000, "the new page is too short to tell"
    after = page.evaluate(NOW, [TITLE, title])
    assert round(first["y"]) == 0 and round(after["y"]) == 0, (first, after)
    assert abs(first["top"] - after["top"]) <= 1, (first, after)


def search(page: Any, words: str, size: tuple[int, int]) -> Callable[[], None]:
    """Ctrl K and the words; returns the press that opens what was found: Enter, or a tap."""
    page.keyboard.press("Control+k")
    field = page.locator("#global-search")
    expect(field).to_be_focused(timeout=SLOW)
    field.fill(words)
    hit = page.get_by_role("option", name=re.compile(f"^{re.escape(words)}")).first
    expect(hit).to_have_attribute("aria-selected", "true", timeout=SLOW)
    return hit.tap if size == PHONE else lambda: page.keyboard.press("Enter")


# A page that is opened stands at its top.


@SIZES
def test_an_environment_found_by_search_opens_at_its_top(opened, world, size):  # noqa: F811
    page = opened(project(world), size, "A1")
    scroll(page, 600)
    go = search(page, "A1-prod", size)
    opens_at_top(page, "A1-prod", go)


@SIZES
def test_a_list_found_by_search_opens_at_its_top(opened, world, size):  # noqa: F811
    page = opened(project(world), size, "A1")
    scroll(page, 600)
    go = search(page, "Servers", size)
    opens_at_top(page, "Servers", go)


def test_a_list_opened_by_the_menu_opens_at_its_top(opened, world):  # noqa: F811
    page = opened(project(world), title="A1")
    scroll(page, 600)
    press(page, page.locator("header").get_by_role("button", name="Projects: switch app"))
    entry = page.get_by_role("menuitem", name="Servers")
    expect(entry).to_be_visible(timeout=SLOW)
    opens_at_top(page, "Servers", entry.click)


def many_environments(world: Any) -> Environment:  # noqa: F811
    """One page of the list (25 rows), long enough to scroll; the returned one is last by name."""
    for n in range(18):
        Environment.objects.create(
            project=world.a1, client=world.a, name=f"t{n:02}", kind="staging"
        )
    return Environment.objects.create(
        project=world.a1, client=world.a, name="zz-last", kind="staging"
    )


def test_a_record_opened_by_a_link_in_a_table_opens_at_its_top(opened, world):  # noqa: F811
    last = many_environments(world)
    page = opened("/environments?view=list&ordering=name")
    name = page.locator("main").get_by_role("link", name=f"{world.a1.name} / {last.name}")
    expect(name).to_be_visible(timeout=SLOW)
    name.scroll_into_view_if_needed()
    frames(page)
    opens_at_top(page, last.name, lambda: press(page, name))


# The same for an address that names a tab.


def test_a_link_to_a_tab_in_a_table_opens_at_the_top(opened, world):  # noqa: F811
    last = many_environments(world)
    make_incident(environment=last)
    page = opened("/environments?view=list&ordering=name")
    link = page.locator("main a[href$='#tab=incidents_tab']")
    expect(link).to_be_visible(timeout=SLOW)
    link.scroll_into_view_if_needed()
    frames(page)
    opens_at_top(page, last.name, lambda: press(page, link))
    assert urlsplit(page.url).fragment == "tab=incidents_tab"


@SIZES
def test_an_address_with_a_tab_of_a_server_opens_at_the_top(opened, world, size):  # noqa: F811
    admin = User.objects.get(username="backname-admin")
    host = Host.objects.create(name="h1", created_by=admin, state="enrolled")
    page = opened(project(world), size, "A1")
    scroll(page, 600)
    opens_at_top(page, "h1", lambda: page.evaluate(FOLLOW, f"/hosts/{host.pk}#tab=health_tab"))


@pytest.mark.parametrize("tab", ["", "#tab=incidents_tab"], ids=["no-tab", "tab"])
def test_the_next_record_of_the_side_list_opens_at_the_top(opened, world, tab):  # noqa: F811
    env = world.envs["A1-prod"]
    page = opened(f"{project(world)}&child={env.pk}{tab}", title=env.name)
    scroll(page, 300)
    other = page.locator("main").get_by_role("link", name="A1-stg").first
    # dispatched: the side list itself may be out of sight at this place
    opens_at_top(page, "A1-stg", lambda: other.dispatch_event("click"))


# What stays as it is.


def test_choosing_a_tab_never_scrolls(opened, world):  # noqa: F811
    env = world.envs["A1-prod"]
    page = opened(f"{project(world)}&child={env.pk}", title=env.name)
    expect(page.locator("main [role=tab]").nth(1)).to_be_attached(timeout=SLOW)
    scroll(page, 150)
    for _ in range(2):  # to a tab, and on to the next
        chosen = page.locator("main [role=tab][aria-selected=false]").last
        name = chosen.inner_text()
        before = urlsplit(page.url).fragment
        chosen.dispatch_event("click")
        until(page, "before => location.hash.slice(1) !== before", before)
        page.wait_for_load_state("networkidle")
        frames(page)
        assert y(page) == 150, name


def test_an_address_with_another_mark_is_left_alone(opened, world):  # noqa: F811
    """A page that knows its own mark (`#field=...`) brings that into view itself."""
    page = opened(project(world), title="A1")
    scroll(page, 400)
    page.evaluate(FOLLOW, f"/clients/{world.a.pk}#field=name")
    trail_ends(page, "A")
    page.wait_for_load_state("networkidle")
    frames(page)
    assert y(page) == 400


@pytest.mark.parametrize("tab", ["", "#tab=incidents_tab"], ids=["no-tab", "tab"])
def test_back_and_forward_put_the_page_where_it_was(opened, world, tab):  # noqa: F811
    env = world.envs["A1-prod"]
    page = opened(f"{project(world)}&child={env.pk}{tab}", title=env.name)
    trail_ends(page, env.name)
    scroll(page, 350)
    page.evaluate(FOLLOW, f"/clients/{world.a.pk}")
    trail_ends(page, "A")
    frames(page)
    scroll(page, 120)
    back(page)
    shown(page, env.name)
    until(page, "() => Math.round(window.scrollY) === 350")
    page.evaluate("history.forward()")
    shown(page, "A")
    until(page, "() => Math.round(window.scrollY) === 120")


def test_one_back_out_of_an_open_window_stays_on_the_page(opened, world):  # noqa: F811
    env = world.envs["A1-prod"]
    page = opened(f"{project(world)}&child={env.pk}", title=env.name)
    trail_ends(page, env.name)
    scroll(page, 250)
    address = page.url
    page.keyboard.press("?")
    expect(page.get_by_role("dialog")).to_be_visible(timeout=SLOW)
    until(page, "() => Boolean(history.state?.__layer)")  # the window's own entry
    back(page)
    expect(page.get_by_role("dialog")).to_have_count(0)
    frames(page)
    assert page.url == address and y(page) == 250


# A new name, then Back.


def renamed_and_back(
    opened: Callable[..., Any],
    world: Any,  # noqa: F811
    size: tuple[int, int],
    change: Callable[[Any], None],
) -> tuple[Any, list[str]]:
    """List of projects, project, environment, Edit, one change, the browser's Back."""
    page = opened("/projects", size)

    def enter(link: Any) -> None:
        link.tap() if size == PHONE else link.click()

    enter(page.locator("main").get_by_role("link", name="A1").first)
    shown(page, "A1")
    enter(page.locator("main").get_by_role("link", name="A1-stg").first)
    shown(page, "A1-stg")
    trail_ends(page, "A1-stg")
    enter(page.get_by_role("button", name="Edit", exact=True))
    expect(page.get_by_role("textbox", name="Name", exact=True)).to_be_visible(timeout=SLOW)
    change(page)
    until(page, "() => !history.state?.__layer")  # a picker's own entry is gone again
    writes: list[str] = []
    page.on("request", lambda r: writes.append(r.url) if r.method == "PATCH" else None)
    with page.expect_response(lambda r: r.request.method == "PATCH", timeout=SLOW):
        back(page)
    return page, writes


def settled_on_the_project(page: Any, world: Any, name: str) -> None:  # noqa: F811
    listed = page.locator("main").get_by_text(name, exact=True).locator("visible=true").first
    expect(listed).to_be_visible(timeout=SLOW)
    page.wait_for_load_state("networkidle")
    frames(page)
    expect(page.get_by_role("heading", name="A1", level=1, exact=True).first).to_be_attached(
        timeout=SLOW
    )
    address = urlsplit(page.url)
    assert address.path == f"/projects/{world.a1.pk}" and "child=" not in address.query, page.url


def on_the_list_of_projects(page: Any) -> None:
    back(page)
    until(page, "() => location.pathname === '/projects'")
    expect(page.locator(TITLE).filter(has_text="Projects").first).to_be_attached(timeout=SLOW)


def new_name(page: Any) -> None:
    page.get_by_role("textbox", name="Name", exact=True).fill("Renamed")


@SIZES
def test_back_after_a_new_name_saves_once_and_leads_to_the_project(opened, world, size):  # noqa: F811
    page, writes = renamed_and_back(opened, world, size, new_name)
    settled_on_the_project(page, world, "Renamed")
    assert len(writes) == 1, writes
    # the page reads its two lists one after the other
    expect(page.locator("main").get_by_text("A1-stg", exact=True)).to_have_count(0, timeout=SLOW)
    on_the_list_of_projects(page)


def test_the_trail_carries_the_new_name(opened, world):  # noqa: F811
    page, _ = renamed_and_back(opened, world, WIDE, new_name)
    settled_on_the_project(page, world, "Renamed")
    labels = "() => (history.state?.breadcrumbs ?? []).map(crumb => crumb.label)"
    assert page.evaluate(labels)[-1:] == ["A1"], page.evaluate(labels)
    old_trail = page.locator("nav[aria-label=Breadcrumb]").filter(has_text="A1-stg")
    expect(old_trail).to_have_count(0)
    page.locator("main").get_by_role("link", name="Renamed").first.click()
    shown(page, "Renamed")
    trail_ends(page, "Renamed")
    assert "A1-stg" not in page.evaluate(labels), page.evaluate(labels)
    expect(old_trail).to_have_count(0)


def test_back_after_a_new_type_saves_once_and_leads_to_the_project(opened, world):  # noqa: F811
    page, writes = renamed_and_back(
        opened, world, WIDE, lambda p: choose(p, "Environment type", "Development")
    )
    settled_on_the_project(page, world, "A1-stg")
    assert len(writes) == 1, writes
    env = Environment.objects.get(pk=world.envs["A1-stg"].pk)
    assert env.kind == "development"
    on_the_list_of_projects(page)


def test_back_with_a_refused_value_stays_on_the_form(opened, world):  # noqa: F811
    def refused(tab: Any) -> None:
        tab.route(
            "**/api/**",
            lambda route: (
                route.fulfill(status=400, json={"name": ["Refused."]})
                if route.request.method == "PATCH"
                else route.fallback()
            ),
        )
        new_name(tab)

    page, _ = renamed_and_back(opened, world, WIDE, refused)
    expect(page.get_by_text("Could not save your changes.").first).to_be_visible(timeout=SLOW)
    page.wait_for_load_state("networkidle")
    frames(page)
    assert f"child={world.envs['A1-stg'].pk}" in page.url, page.url
    expect(page.get_by_role("textbox", name="Name", exact=True)).to_have_value("Renamed")
