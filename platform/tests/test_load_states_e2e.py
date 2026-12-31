"""Decision 0175 in the built browser app: "Try again" on the slow badge asks the server again.
A browser holds back a second equal request while the first hangs, so only a browser can tell."""

import re

import pytest
from playwright.sync_api import Page, Route, expect

from base.tenancy.models import Client, Project
from base.tests.outbox_helpers import committed

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]
RECORD_API = re.compile(r"/api/v1/models/tenancy.project/\d+/?$")
ATTENTION_API = re.compile(r"/api/v1/attention\?ordering")
FORM_CODE = re.compile(r"/RecordForm-[^/]*\.js")


def hang_first(page: Page, pattern: re.Pattern[str]):
    """Never answer the first request; let every later one through."""
    held: list[Route] = []
    page.route(pattern, lambda r: held.append(r) if not held else r.continue_())
    return held


def try_again(page: Page):
    badge = page.get_by_role("status").filter(has_text="Loading…")
    button = badge.get_by_role("button", name="Try again")
    expect(button).to_be_visible(timeout=15000)
    button.click()


def test_try_again_asks_again_on_a_first_load(page: Page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    held = hang_first(page, ATTENTION_API)
    page.goto(f"{live_server.url}/attention", wait_until="commit")
    try_again(page)
    settled(page)
    expect(page.locator("main h1")).to_have_text("Attention")
    expect(page.get_by_role("group", name="List pages")).to_be_visible()
    assert len(held) == 1


def test_try_again_keeps_the_list_until_the_record_answers(page: Page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/projects?view=list")
    settled(page)
    link = page.get_by_role("grid").get_by_role("link").first
    name = link.inner_text()
    held: list[Route] = []
    page.route(RECORD_API, lambda r: held.append(r))
    link.click()
    try_again(page)
    page.wait_for_timeout(1000)
    assert len(held) == 2
    expect(page.get_by_role("heading", name="Projects", exact=True)).to_be_visible()
    held[1].continue_()
    expect(page.get_by_role("heading", name=name, exact=True)).to_be_visible(timeout=10000)


def open_record_holding(page: Page, live_server, ui_world, code: re.Pattern[str]):
    """A record from its first load, with no answer yet for the form's code that matches."""
    held: list[Route] = []
    page.route(code, lambda route: held.append(route))
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/projects/{ui_world['prod'].project.pk}", wait_until="commit")
    settled(page)
    expect(page.get_by_role("tab").first).to_be_visible()
    assert held
    return held


def lose_form_code(page: Page, held: list[Route]):
    lose_network(page)
    for route in held:
        route.abort()
    held.clear()
    page.unroute(FORM_CODE)


def fail(route: Route):
    route.fulfill(status=500, content_type="application/json", body='{"error_id":"7F3A"}')


def asking(page: Page):
    """The message stands, and its button says that it asks."""
    button = page.locator("main").get_by_role("button", name="Try again")
    expect(button).to_have_attribute("data-loading", "true")


@pytest.mark.parametrize(
    ("address", "rows", "open_it", "reopens"),
    [
        (
            "/projects/{project}",
            r"/api/v1/models/[^/]*repositor[^?]*\?",
            lambda page: page.get_by_role("tab", name="Repositories").click(),
            True,
        ),
        (
            "/projects?view=list&group_by=client",
            r"/api/v1/models/tenancy\.project/\?.*client=",
            lambda page: page.get_by_role("button", name="Acme Trading (1)").click(),
            False,
        ),
        ("/projects/{project}", r"/api/v1/mail/threads/", lambda page: None, False),
    ],
)
def test_try_again_in_a_part_shows_that_it_asks(
    page: Page, live_server, ui_world, address, rows, open_it, reopens
):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    pattern = re.compile(rows)
    page.route(pattern, fail)
    page.goto(f"{live_server.url}{address.format(project=ui_world['prod'].project.pk)}")
    open_it(page)
    button = page.locator("main").get_by_role("button", name="Try again")
    expect(button).to_be_visible(timeout=10000)
    page.route(pattern, lambda r: None)
    button.click()
    asking(page)
    if reopens:  # a tab left and opened again
        page.get_by_role("tab").first.click()
        open_it(page)
        asking(page)


@pytest.mark.parametrize(
    ("link", "there"),
    [('header a[href="/clients"]', "main [role=grid]"), ('a[href="/home"]', "main h1")],
)
def test_a_first_visit_without_a_network_opens_when_it_is_back(
    page: Page, live_server, ui_world, link, there
):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/projects?view=list")
    settled(page)
    page.context.set_offline(True)
    page.locator(link).first.click()
    expect(page.get_by_text("Nothing to show yet")).to_be_visible(timeout=10000)
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(page.get_by_role("button", name="Retry now")).to_be_visible()
    page.context.set_offline(False)
    expect(page.get_by_text("Nothing to show yet")).to_have_count(0, timeout=20000)
    expect(page.locator(there).first).to_be_visible(timeout=20000)


def widths(page: Page):
    settled(page)
    page.wait_for_timeout(500)
    return page.locator("main th[data-column]").evaluate_all(
        "cells => cells.map(c => Math.round(c.getBoundingClientRect().width))"
    )


def test_columns_after_try_again_are_those_of_a_normal_load(page: Page, live_server, ui_world):
    # a long client name, so the columns have something to measure
    long = Client.objects.create(
        name="Gulf Coast Contracting and Industrial Services Company", slug="long-client"
    )
    Project.objects.create(name="Gulf ERP", client=long)
    authenticate(page, live_server, ui_world["users"]["administrator"])
    address = f"{live_server.url}/projects?view=list"
    page.goto(address)
    expect(page.get_by_role("grid")).to_be_visible()
    normal = widths(page)
    pattern = re.compile(r"/api/v1/models/tenancy\.project/(\?|$)")
    page.route(pattern, fail)
    page.goto(address)
    button = page.get_by_role("button", name="Try again")
    expect(button).to_be_visible(timeout=10000)
    page.unroute(pattern)
    button.click()
    expect(page.get_by_role("grid")).to_be_visible()
    assert widths(page) == normal


def lose_network(page: Page):
    page.evaluate("window.__same = 1")
    page.context.set_offline(True)


def back_on_the_same_page(page: Page):
    """The network returns; nothing loaded the page anew meanwhile."""
    page.context.set_offline(False)
    expect(page.get_by_role("button", name="Retry now")).to_have_count(0, timeout=40000)
    assert page.evaluate("window.__same") == 1


def test_search_more_without_a_network_keeps_what_was_typed(page: Page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/projects/new")
    settled(page)
    name = page.locator("main form :is(input, textarea):visible").first
    name.fill("Typed and not saved")
    page.locator("main [role=combobox]").last.click()
    more = page.get_by_role("option", name=re.compile("Search more"))
    expect(more).to_be_visible()
    lose_network(page)
    more.click()
    expect(page.get_by_role("button", name="Retry now")).to_be_visible(timeout=10000)
    expect(name).to_have_value("Typed and not saved")
    back_on_the_same_page(page)
    expect(page.get_by_role("dialog")).to_be_visible(timeout=10000)
    expect(page.locator("main form :is(input, textarea)").first).to_have_value(
        "Typed and not saved"
    )


def test_the_command_menu_without_a_network_leaves_the_app(page: Page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/projects/{ui_world['prod'].project.pk}")
    settled(page)
    heading = page.locator("main h1")
    lose_network(page)
    page.keyboard.press("Control+k")
    expect(page.get_by_role("button", name="Retry now")).to_be_visible(timeout=10000)
    expect(page.get_by_role("banner")).to_be_visible()
    expect(heading).to_be_visible()
    back_on_the_same_page(page)
    expect(page.get_by_role("option").first).to_be_visible(timeout=10000)


def test_the_search_panel_without_a_network_keeps_the_rows(page: Page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/projects?view=list")
    settled(page)
    rows = page.get_by_role("grid").get_by_role("link")
    count = rows.count()
    lose_network(page)
    page.get_by_role("button", name="Search options").click()
    expect(page.get_by_role("button", name="Retry now", include_hidden=True)).to_be_visible(
        timeout=10000
    )
    page.wait_for_timeout(1000)
    expect(page.locator("main [role=grid] a")).to_have_count(count)
    page.context.set_offline(False)
    expect(page.get_by_role("region", name="Favourites")).to_be_visible(timeout=40000)
    page.wait_for_load_state("networkidle")
    assert page.evaluate("window.__same") == 1


def test_edit_without_a_network_opens_the_form_at_once(page: Page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    project = ui_world["prod"].project
    page.goto(f"{live_server.url}/projects/{project.pk}")
    settled(page)
    page.wait_for_load_state("networkidle")  # the form's code has come with the page
    title = page.locator("main h1").inner_text()
    lose_network(page)
    page.get_by_role("button", name="Edit", exact=True).click()
    expect(page.get_by_role("button", name="Discard changes")).to_be_visible(timeout=10000)
    name = page.locator("main form textarea:visible").first
    expect(name).to_have_value(title)
    expect(page.get_by_role("tab").first).to_be_visible()
    page.wait_for_timeout(2000)
    expect(page.get_by_text("Waiting for the connection…")).to_have_count(0)
    expect(page.get_by_role("button", name="Retry now")).to_have_count(0)
    back_on_the_same_page(page)
    name.fill("Changed after the network was lost")
    page.keyboard.press("Control+s")
    expect(page.locator("main h1")).to_have_text("Changed after the network was lost")
    project.refresh_from_db()
    assert project.name == "Changed after the network was lost"


def test_a_form_that_opens_late_leaves_the_note_being_written(page: Page, live_server, ui_world):
    held = open_record_holding(page, live_server, ui_world, FORM_CODE)
    title = page.locator("main h1").inner_text()
    page.get_by_role("button", name="Log note").first.click()
    note = page.locator("main textarea:visible").last
    lose_form_code(page, held)
    page.get_by_role("button", name="Edit", exact=True).click()
    expect(page.get_by_text("Waiting for the connection…")).to_be_visible(timeout=10000)
    note.click()
    page.keyboard.type("Before ")
    back_on_the_same_page(page)
    expect(page.get_by_role("button", name="Discard")).to_be_visible(timeout=10000)
    page.keyboard.type("and after")
    expect(note).to_have_value("Before and after")
    expect(page.locator("main form :is(input, textarea):visible").first).to_have_value(title)
    expect(page.get_by_text("Waiting for the connection…")).to_have_count(0)


def test_a_failed_tab_opened_again_asks_again(page: Page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/projects/{ui_world['prod'].project.pk}")
    settled(page)
    pattern = re.compile(r"/api/v1/models/source\.repository/\?")
    page.route(pattern, fail)
    failed = page.locator("main p[role=alert]")
    page.get_by_role("tab", name="Repositories").click()
    expect(failed).to_be_visible(timeout=10000)
    page.unroute(pattern)
    page.wait_for_timeout(5500)  # a failure of a moment ago is not asked again
    page.get_by_role("tab", name="Environments").click()
    expect(failed).to_have_count(0)
    page.get_by_role("tab", name="Repositories").click()
    expect(page.get_by_role("tabpanel", name="Repositories")).to_be_visible()
    expect(failed).to_have_count(0, timeout=5000)


@pytest.mark.parametrize(
    ("address", "rows"),
    [
        ("/projects?view=list", r"/api/v1/models/tenancy\.project/(\?|$)"),
        ("/projects/{project}", r"/api/v1/models/tenancy\.project/\d+/?$"),
        ("/attention", r"/api/v1/attention\?ordering"),
    ],
)
def test_the_refresh_notice_ends_where_what_follows_ends(
    page: Page, live_server, ui_world, address, rows
):
    page.set_viewport_size({"width": 1800, "height": 900})
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.clock.install()
    page.goto(live_server.url + address.format(project=ui_world["prod"].project.pk))
    expect(page.locator("main h1")).to_be_visible()
    page.clock.run_for(2000)
    page.wait_for_load_state("networkidle")
    page.route(re.compile(rows), fail)
    notice = page.locator("main p[role=alert]")
    for _ in range(2):  # one failure nobody asked for is not said, the second is
        page.clock.fast_forward(120000)
        page.evaluate("window.dispatchEvent(new Event('visibilitychange'))")
        for _ in range(10):
            page.clock.run_for(1000)
            page.wait_for_timeout(200)
    expect(notice).to_be_visible()
    # what follows is the table's card or the sheet; beside a chatter, the sheet is its column
    right = """n => { let e = n.nextElementSibling;
        if (getComputedStyle(e).display === 'grid') e = e.firstElementChild;
        return [n, e].map(x => Math.round(x.getBoundingClientRect().right)) }"""
    notice_end, next_end = notice.evaluate(right)
    assert notice_end == next_end


def test_a_change_saved_without_a_network_is_stored_when_it_is_back(
    page: Page, live_server, ui_world
):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    project = ui_world["prod"].project
    page.goto(f"{live_server.url}/projects/{project.pk}")
    settled(page)
    page.get_by_role("button", name="Edit", exact=True).click()
    name = page.locator("main form :is(input, textarea):visible").first
    name.fill("Saved while away")
    lose_network(page)
    page.keyboard.press("Control+s")
    expect(page.get_by_role("button", name="Retry now")).to_be_visible(timeout=10000)
    back_on_the_same_page(page)
    page.wait_for_load_state("networkidle")
    expect(page.locator("main h1")).to_have_text("Saved while away")
    project.refresh_from_db()
    assert project.name == "Saved while away"


@pytest.mark.parametrize(
    "open_it",
    [
        lambda page: page.get_by_role("button", name="Inbox").click(),
        lambda page: page.get_by_role("button", name=re.compile("switch app")).click(),
        lambda page: page.keyboard.press("?"),
    ],
    ids=["bell", "app_menu", "shortcuts"],
)
def test_a_part_of_the_frame_without_a_network_leaves_the_app(
    page: Page, live_server, ui_world, open_it
):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/projects?view=list")
    settled(page)
    lose_network(page)
    open_it(page)
    page.wait_for_timeout(2000)
    page.context.set_offline(False)
    page.wait_for_timeout(3000)
    page.wait_for_load_state("networkidle")
    expect(page.get_by_text("Something went wrong")).to_have_count(0)
    expect(page.get_by_text("This page did not load")).to_have_count(0)
    expect(page.locator("main [role=grid]")).to_have_count(1)
    assert page.evaluate("window.__same") == 1


def test_first_tab_rows_that_fail_say_one_thing(page: Page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.add_init_script("""
        window.__said = [];
        setInterval(() => {
          const said = document.querySelector('main p[role=alert]')?.textContent;
          if (said && said !== window.__said.at(-1)) window.__said.push(said);
        }, 20);
    """)
    page.route(re.compile(r"/api/v1/models/tenancy\.environment/\?"), fail)
    page.goto(f"{live_server.url}/projects/{ui_world['prod'].project.pk}")
    expect(page.locator("main p[role=alert]")).to_be_visible(timeout=10000)
    page.wait_for_timeout(3000)
    assert len(page.evaluate("window.__said")) == 1, page.evaluate("window.__said")


def test_failed_favourites_say_only_the_heading_and_the_button(page: Page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.route(re.compile(r"accounts\.savedfilter"), fail)
    page.goto(f"{live_server.url}/projects?view=list")
    expect(page.get_by_role("grid")).to_be_visible()
    page.get_by_role("button", name="Search options").click()
    column = page.get_by_role("region", name="Favourites")
    expect(column.get_by_role("button", name="Try again")).to_be_visible(timeout=10000)
    expect(column.get_by_text("This did not load")).to_be_visible()
    expect(column.locator("p")).to_be_hidden()
    page.set_viewport_size({"width": 375, "height": 800})
    words = column.get_by_text("This did not load").bounding_box()
    button = column.get_by_role("button", name="Try again").bounding_box()
    assert words and button
    beside = button["x"] - (words["x"] + words["width"])
    below = button["y"] - (words["y"] + words["height"])
    assert max(beside, below) >= 8, (beside, below)


def test_the_form_comes_with_the_parts_it_draws(page: Page, live_server, ui_world):
    parts = re.compile(r"/(ReferencePicker|LineTable)-[^/]*\.js")
    held = open_record_holding(page, live_server, ui_world, parts)
    page.get_by_role("button", name="Edit", exact=True).click()
    page.wait_for_timeout(1000)
    expect(page.get_by_role("button", name="Discard changes")).to_have_count(0)
    for route in held:
        route.continue_()
    page.unroute(parts)
    expect(page.get_by_role("button", name="Discard changes")).to_be_visible(timeout=10000)


def test_the_record_does_not_wait_for_the_forms_code(page: Page, live_server, ui_world):
    held = open_record_holding(page, live_server, ui_world, FORM_CODE)
    page.get_by_role("button", name="Log note").first.click()
    note = page.get_by_role("textbox", name="Note", exact=True)
    note.fill("Written while the form is on its way")
    discard = page.get_by_role("button", name="Discard changes")
    page.get_by_role("button", name="Edit", exact=True).click()
    page.wait_for_timeout(1000)
    expect(discard).to_have_count(0)
    for route in held:
        route.continue_()
    page.unroute(FORM_CODE)
    expect(discard).to_be_visible(timeout=10000)
    expect(note).to_have_value("Written while the form is on its way")


@pytest.mark.parametrize("box", ["new note", "old note"])
def test_the_cursor_stays_in_a_note_when_the_form_opens_and_closes(
    page: Page, live_server, ui_world, box
):
    held = open_record_holding(page, live_server, ui_world, FORM_CODE)
    title = page.locator("main h1").inner_text()
    page.get_by_role("button", name="Log note").first.click()
    note = page.get_by_role("textbox", name="Note", exact=True)
    if box == "old note":
        note.fill("Kept.")
        page.keyboard.press("Control+Enter")
        page.get_by_role("button", name="Edit note").click()
        note = page.get_by_role("textbox", name="Text of the note")
        expect(note).to_be_focused()
    page.get_by_role("button", name="Edit", exact=True).click()
    note.click()
    page.keyboard.press("Control+End")
    typed = note.input_value() + " before "
    page.keyboard.type(" before ")
    for route in held:
        route.continue_()
    page.unroute(FORM_CODE)
    # one key at a time, across the moment the form opens
    discard = page.get_by_role("button", name="Discard changes")
    for _ in range(100):
        page.keyboard.type("a")
        typed += "a"
        if discard.count():
            break
        page.wait_for_timeout(50)
    page.keyboard.type(" open ")
    expect(note).to_have_value(typed + " open ")
    expect(page.locator("main form :is(input, textarea):visible").first).to_have_value(title)
    page.keyboard.press("Control+s")
    expect(discard).to_have_count(0)
    page.keyboard.type("closed")
    expect(note).to_have_value(typed + " open closed")


@pytest.mark.parametrize("window", ["search more", "clear history"])
def test_a_window_waited_for_does_not_open_over_writing(page: Page, live_server, ui_world, window):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    counted: list[str] = []
    page.on("request", lambda r: counted.append(r.url))
    if window == "search more":
        page.goto(f"{live_server.url}/projects/new")
        settled(page)
        other = page.locator("main form :is(input, textarea):visible").first
        more = page.get_by_role("option", name=re.compile("Search more"))

        def reach() -> None:
            page.locator("main [role=combobox]").last.click()
            expect(more).to_be_visible()

        press = more.click
    else:
        page.goto(f"{live_server.url}/projects/{ui_world['prod'].project.pk}")
        settled(page)
        page.get_by_role("button", name="Log note").first.click()
        other = page.get_by_role("textbox", name="Note", exact=True)

        def reach() -> None:
            page.get_by_role("button", name="Record actions").click()

        press = page.get_by_role("menuitem", name="Clear history", exact=True).click
    reach()
    lose_network(page)
    press()
    expect(page.get_by_text("Waiting for the connection…")).to_be_visible(timeout=10000)
    other.click()
    page.keyboard.type("written ")
    back_on_the_same_page(page)
    for _ in range(30):
        page.keyboard.type("a")
        page.wait_for_timeout(100)
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(other).to_have_value("written " + "a" * 30)
    assert [url for url in counted if "messages/?page_size=1" in url] == []
    reach()  # pressed again, it opens
    press()
    expect(page.get_by_role("dialog")).to_be_visible(timeout=10000)


def test_the_waiting_badge_stays_until_the_part_is_there(page: Page, live_server, ui_world):
    held = open_record_holding(page, live_server, ui_world, FORM_CODE)
    waiting = page.get_by_text("Waiting for the connection…")
    lose_form_code(page, held)
    page.get_by_role("button", name="Edit", exact=True).click()
    expect(waiting).to_be_visible(timeout=10000)
    page.route(FORM_CODE, lambda route: held.append(route))
    back_on_the_same_page(page)
    page.wait_for_timeout(2000)
    assert held
    expect(waiting).to_be_visible()
    expect(page.get_by_text("Loading…", exact=True)).to_have_count(0)
    for route in held:
        route.continue_()
    expect(page.get_by_role("button", name="Discard changes")).to_be_visible(timeout=10000)
    expect(waiting).to_have_count(0)


@pytest.mark.parametrize("box", ["new note", "old note"])
@pytest.mark.parametrize("width", [1800, 1440, 375])
def test_a_note_stays_where_it_is_when_the_form_opens_and_closes(
    page: Page, live_server, ui_world, box, width
):
    page.set_viewport_size({"width": width, "height": 900})
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/projects/{ui_world['prod'].project.pk}")
    settled(page)
    page.get_by_role("button", name="Log note").first.click()
    note = page.get_by_role("textbox", name="Note", exact=True)
    if box == "old note":
        note.fill("Kept.")
        page.keyboard.press("Control+Enter")
        page.get_by_role("button", name="Edit note").click()
        note = page.get_by_role("textbox", name="Text of the note")
        expect(note).to_be_focused()
    discard = page.get_by_role("button", name="Discard changes")
    edit = page.get_by_role("button", name="Edit", exact=True)

    def top() -> float:
        at = note.bounding_box()
        assert at
        return at["y"]

    def place() -> float:
        """The note in the middle of the window, being written."""
        page.wait_for_load_state("networkidle")
        note.evaluate("n => { n.scrollIntoView({block: 'center'}); n.focus() }")
        return top()

    def stayed(before: float) -> None:
        page.wait_for_load_state("networkidle")
        page.wait_for_timeout(500)
        assert abs(top() - before) <= 2, (before, top())

    for close in ["save", "discard"]:
        before = place()
        edit.evaluate("b => b.click()")  # pressed without scrolling to it or taking the focus
        expect(discard).to_be_visible(timeout=10000)
        stayed(before)
        before = place()
        if close == "save":
            page.keyboard.press("Control+s")
        else:
            discard.evaluate("b => b.click()")
        expect(discard).to_have_count(0)
        stayed(before)


def test_discard_pressed_by_mouse_leaves_the_note_in_its_place(page: Page, live_server, ui_world):
    page.set_viewport_size({"width": 1800, "height": 900})
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/projects/{ui_world['prod'].project.pk}")
    settled(page)
    page.get_by_role("button", name="Log note").first.click()
    note = page.get_by_role("textbox", name="Note", exact=True)
    page.get_by_role("button", name="Edit", exact=True).click()
    discard = page.get_by_role("button", name="Discard changes")
    expect(discard).to_be_visible(timeout=10000)
    page.wait_for_load_state("networkidle")
    before = note.bounding_box()
    discard.click()
    expect(discard).to_have_count(0)
    page.wait_for_timeout(500)
    after = note.bounding_box()
    assert before and after
    assert abs(after["y"] - before["y"]) <= 2, (before, after)
