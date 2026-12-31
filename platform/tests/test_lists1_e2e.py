"""The search box, the pages and the rows of every list, in the browser (packet lists1)."""

import re
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from django.utils import timezone
from playwright.sync_api import FloatRect, Page, Route, expect

from base.tenancy.models import Environment
from base.tests.outbox_helpers import committed
from fleet.tests.agents_helpers import make_host
from monitoring.tests.alerts_helpers import make_incident

from .test_attention_counts_once import foreign_backup, shared
from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]

WIDTHS = pytest.mark.parametrize("width", [1440, 375])
LISTS = pytest.mark.parametrize("route", ["attention", "environments"])
LONG = "A very long incident subject about the production database that stopped answering " * 2


@pytest.fixture(autouse=True)
def patient():
    # a busy machine takes longer than the usual five seconds to show a page
    expect.set_options(timeout=30_000)
    yield
    expect.set_options(timeout=5_000)


def start(page: Page, live_server, ui_world, address: str, width: int = 1440, height: int = 900):
    page.set_viewport_size({"width": width, "height": height})
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/{address}")
    expect(page.locator("main table")).to_be_visible(timeout=45000)
    return page.get_by_role("combobox", name="Search this list")


def query(page: Page) -> dict[str, list[str]]:
    return parse_qs(urlsplit(page.url).query)


def chip(page: Page, words: str):
    return page.get_by_role("button", name=f"Remove filter: {words}")


def search_by(page: Page, box, field: str, words: str):
    box.fill(words)
    page.get_by_role("button", name=f"Search {field} for: {words}").click()


@WIDTHS
@LISTS
def test_a_search_by_one_field_is_a_tag(page: Page, live_server, ui_world, route, width):
    make_incident(environment=ui_world["prod"], subject="Acme is down")
    beta = Environment.objects.get(name="Beta ERP / Production")
    make_incident(environment=beta, subject="Beta is down")
    # every row on one page
    box = start(page, live_server, ui_world, f"{route}?page_size=100", width)
    main = page.locator("main table")
    by = "item" if route == "attention" else "name"
    search_by(page, box, "client", "beta")
    expect(chip(page, "Client: beta")).to_be_visible()
    expect(box).to_have_value("")
    expect(main).not_to_contain_text("Acme is down")
    expect(main).to_contain_text("Beta")
    # another field: both must match
    search_by(page, box, by, "zzz")
    expect(chip(page, f"{by.capitalize()}: zzz")).to_be_visible()
    expect(chip(page, "Client: beta")).to_be_visible()
    expect(main).not_to_contain_text("Beta")
    chip(page, f"{by.capitalize()}: zzz").click()
    expect(main).to_contain_text("Beta")
    # the same field again: either
    search_by(page, box, "client", "acme")
    expect(chip(page, "Client: acme")).to_be_visible()
    expect(main).to_contain_text("Acme")
    expect(main).to_contain_text("Beta")
    both = page.url
    page.reload()
    expect(chip(page, "Client: beta")).to_be_visible()
    expect(chip(page, "Client: acme")).to_be_visible()
    expect(box).to_have_value("")
    chip(page, "Client: beta").click()
    expect(chip(page, "Client: beta")).to_have_count(0)
    expect(main).not_to_contain_text("Beta")
    page.go_back()
    expect(page).to_have_url(both)
    expect(chip(page, "Client: beta")).to_be_visible()


def test_a_tag_stays_in_a_saved_filter(page: Page, live_server, ui_world):
    box = start(page, live_server, ui_world, "environments")
    search_by(page, box, "client", "beta")
    expect(page.locator("main table tbody tr")).to_have_count(1)
    search_by(page, box, "name", "production")
    expect(chip(page, "Name: production")).to_be_visible()
    page.get_by_role("button", name="Search options").click()
    page.get_by_role("button", name="Save current search").click()
    page.get_by_label("Favourite name").fill("Beta production")
    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_role("button", name="Beta production", exact=True)).to_be_visible()
    page.goto(live_server.url + "/environments")
    page.get_by_role("button", name="Search options").click()
    page.get_by_role("button", name="Beta production", exact=True).click()
    # one tag for all of it, as Odoo shows a favourite
    expect(page.get_by_role("button", name="Remove Beta production")).to_be_visible()
    expect(chip(page, "Client: beta")).to_have_count(0)
    expect(box).to_have_value("")
    expect(page.locator("main table tbody tr")).to_have_count(1)


@WIDTHS
@LISTS
def test_arrow_keys_walk_the_suggestions(page: Page, live_server, ui_world, route, width):
    box = start(page, live_server, ui_world, route, width, 500)
    box.click()
    box.press_sequentially("acme")
    everything = page.get_by_role("button", name="Search all fields for: acme")
    suggestions = page.locator("#list-search-panel button").filter(has_text=re.compile("for: acme"))
    expect(everything).to_be_visible()
    number = suggestions.count()
    assert number >= 3
    before = page.evaluate("scrollY")
    for at in range(number):
        page.keyboard.press("ArrowDown")
        expect(suggestions.nth(at)).to_be_focused()
    page.keyboard.press("ArrowDown")  # the last one stays
    expect(suggestions.nth(number - 1)).to_be_focused()
    for at in reversed(range(number - 1)):
        page.keyboard.press("ArrowUp")
        expect(suggestions.nth(at)).to_be_focused()
    page.keyboard.press("ArrowUp")
    expect(box).to_be_focused()
    page.keyboard.press("ArrowDown")  # down again, from the box
    expect(suggestions.nth(0)).to_be_focused()
    assert page.evaluate("scrollY") == before
    page.keyboard.press("Escape")
    expect(everything).to_have_count(0)
    expect(box).to_be_focused()
    page.keyboard.press("ArrowDown")
    expect(everything).to_be_focused()
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")
    tag = re.compile(r"^Remove filter: \w+: acme$")
    expect(page.get_by_role("button", name=tag)).to_be_visible()


@pytest.mark.parametrize("route", ["attention?page_size=100", "environments"])
def test_opening_the_panel_leaves_the_page_where_it_is(page: Page, live_server, ui_world, route):
    for index in range(28):
        make_incident(environment=ui_world["envs"][index], subject=f"Down {index:02}")
    box = start(page, live_server, ui_world, route, 1440, 600)
    expect(page.locator("main tbody tr").nth(20)).to_be_attached()
    options = page.get_by_role("button", name="Search options")
    panel = page.locator("#list-search-panel")
    # the real mouse: a locator's click would first scroll the stuck box "into view" itself
    spots = {"click": box.bounding_box(), "caret": options.bounding_box()}
    for how in ("click", "caret", "key", "type"):
        page.evaluate("scrollTo(0, 200)")
        page.wait_for_function("scrollY === 200")
        if how in spots:
            at = spots[how]
            assert at
            page.mouse.click(at["x"] + 10, at["y"] + at["height"] / 2)
        else:
            box.evaluate("element => element.focus({preventScroll: true})")
            page.keyboard.press("ArrowDown" if how == "key" else "a")
        expect(panel).to_be_visible()
        page.wait_for_timeout(600)
        assert page.evaluate("scrollY") == 200, how
        page.keyboard.press("Escape")
        expect(panel).to_have_count(0)
        page.wait_for_timeout(600)
        assert page.evaluate("scrollY") == 200, f"{how}, closed"
        box.fill("")
        box.evaluate("element => element.blur()")


def test_next_and_previous_do_not_carry_the_view_to_an_address_of_its_own(
    page: Page, live_server, ui_world
):
    beta = Environment.objects.get(name="Beta ERP / Production")
    shared("shared-odoo", "needs_separation", ui_world["prod"], beta)
    # incidents of servers: a server's page has another view, which no click would open
    for index in range(2):
        make_incident(
            host=make_host(),
            subject=f"Down {index}",
            opened_at=timezone.now() - timedelta(hours=index + 1),
        )
    start(page, live_server, ui_world, "attention")
    links = page.locator("main tbody tr td:nth-child(2) a")
    expect(links.nth(2)).to_be_visible()
    addresses = [str(links.nth(at).get_attribute("href")) for at in range(3)]
    first = next(at for at, href in enumerate(addresses) if "view=workspace" in href)
    assert first < 2 and "?" not in addresses[2], addresses
    links.nth(first).click()
    pager = page.get_by_role("group", name="Records in this list")
    for at in range(first + 1, 3):
        pager.get_by_role("button", name="Next record").click()
        expect(pager).to_contain_text(f"{at + 1} /")
        expect(page).to_have_url(live_server.url + addresses[at])


def test_next_of_a_record_of_an_ordinary_list_is_the_record_as_by_a_click(
    page: Page, live_server, ui_world
):
    start(page, live_server, ui_world, "environments")
    rows = page.locator("main tbody tr td:first-child a")
    rows.nth(1).click()
    pager = page.get_by_role("group", name="Records in this list")
    expect(pager).to_contain_text("2 /", timeout=45000)
    by_click = page.url
    page.go_back()
    rows.nth(0).click()
    pager = page.get_by_role("group", name="Records in this list")
    expect(pager).to_contain_text("1 /")
    pager.get_by_role("button", name="Next record").click()
    expect(page).to_have_url(by_click)


def columns(page: Page) -> list[float]:
    expect(page.locator("main thead th").first).to_be_visible()
    page.wait_for_timeout(500)
    found: list[float] = page.evaluate(
        "[...document.querySelectorAll('main thead th')]"
        ".map(th => Math.round(th.getBoundingClientRect().x))"
    )
    return found


@pytest.mark.parametrize("route", ["attention", "environments"])
def test_columns_keep_their_width_while_paging(page: Page, live_server, ui_world, route):
    beta = Environment.objects.get(name="Beta ERP / Production")
    for index, env in enumerate((ui_world["prod"], beta)):
        make_incident(environment=env, subject=LONG + str(index))
        make_incident(environment=ui_world["envs"][index], subject=f"b{index}")
    for index, env in enumerate(ui_world["envs"][3:6]):
        env.name = f"Zz a considerably longer environment name than all the others {index}" * 2
        env.save()
    start(page, live_server, ui_world, f"{route}?page_size=2", 1440)
    first = columns(page)
    for _ in range(2):
        shown = page.locator("main tbody").inner_text()
        page.get_by_role("button", name="Next page").click()
        expect(page.locator("main tbody")).not_to_have_text(shown, use_inner_text=True)
        assert columns(page) == first
    # the window's width changes: measured again
    page.set_viewport_size({"width": 1280, "height": 900})
    assert columns(page) != first


@WIDTHS
def test_a_cut_item_shows_itself_whole(page: Page, live_server, ui_world, width):
    make_incident(environment=ui_world["prod"], subject=LONG)
    start(page, live_server, ui_world, "attention", width)
    link = page.locator("main tbody").get_by_role("link", name=re.compile("A very long"))
    cell = page.locator("main tbody td[data-column=label] > div").filter(
        has=page.get_by_role("link", name=re.compile("A very long"))
    )
    cut = cell.evaluate(
        "cell => [cell, ...cell.querySelectorAll('*')].some(p => p.scrollWidth > p.clientWidth)"
    )
    if width == 1440:
        assert cut
    for act in (link.hover, link.focus):
        cell.evaluate("cell => cell.removeAttribute('title')")
        page.mouse.move(0, 0)
        act()
        if cut:
            expect(cell).to_have_attribute("title", re.compile(re.escape(LONG.strip()[:120])))
        else:
            expect(link).to_be_visible()


def test_items_end_without_a_stop_and_name_a_database(page: Page, live_server, ui_world):
    beta = Environment.objects.get(name="Beta ERP / Production")
    shared("shared-odoo", "needs_separation", ui_world["prod"], beta)
    foreign_backup(ui_world["prod"])
    start(page, live_server, ui_world, "attention")
    table = page.locator("main tbody")
    expect(table.get_by_role("link", name=re.compile("^Database acme, "))).to_be_visible()
    for name in table.locator("td[data-column=label] a").all_inner_texts():
        assert not name.endswith("."), name


@pytest.mark.parametrize("route", ["attention", "environments"])
def test_control_k_opens_the_search_from_a_button(page: Page, live_server, ui_world, route):
    start(page, live_server, ui_world, route)
    button = page.get_by_role("button", name="Search options")
    if route == "attention":
        button = page.locator("main").get_by_role("button", name="Next page")
    button.focus()
    expect(button).to_be_focused()
    page.keyboard.press("Control+k")
    name = "Search projects, servers and everything else"
    expect(page.get_by_role("combobox", name=name)).to_be_focused()


@pytest.mark.parametrize("opener", ["keys", "magnifier"])
def test_the_search_opens_at_once_over_an_open_panel(page: Page, live_server, ui_world, opener):
    start(page, live_server, ui_world, "environments")
    page.get_by_role("button", name="Search options").click()
    panel = page.get_by_role("dialog", name="Search options")
    expect(panel).to_be_visible()
    if opener == "keys":
        page.keyboard.press("Control+k")
    else:
        page.locator("#open-search").click()
    expect(panel).to_have_count(0)
    # the list took the focus back two frames after its panel closed
    page.wait_for_timeout(500)
    page.keyboard.type("zz")
    expect(page.locator("#global-search")).to_have_value("zz")


@pytest.mark.parametrize("width", [1440, 1100])
def test_the_columns_of_a_narrow_panel_stand_under_each_other(
    page: Page, live_server, ui_world, width
):
    start(page, live_server, ui_world, "environments", width)
    page.get_by_role("button", name="Search options").click()
    panel = page.get_by_role("dialog", name="Search options")
    expect(panel.get_by_role("region", name="Favourites")).to_be_visible()
    boxes = [c.bounding_box() for c in panel.get_by_role("region").all()]
    lefts = [round(box["x"]) for box in boxes if box]
    assert len(lefts) == 3
    assert len(set(lefts)) == (1 if width == 1100 else 3), lefts


def held_back(page: Page) -> list[Route]:
    """The list's requests for a search stay unanswered: the address is ahead of the screen."""
    held: list[Route] = []
    asked = re.compile(r"/api/v1/(attention|models/tenancy\.environment/)\?.*search=")
    page.route(asked, lambda request: held.append(request))
    return held


def answer(page: Page, held: list[Route]) -> None:
    page.unroute_all(behavior="ignoreErrors")
    for route in held:
        try:
            route.continue_()
            # served before the test ends, or it runs into the next test's database
            route.request.response()
        except Exception:  # the page gave the request up
            pass


@LISTS
def test_a_second_search_before_the_first_has_loaded_keeps_both(
    page: Page, live_server, ui_world, route
):
    box = start(page, live_server, ui_world, f"{route}?page_size=100")
    held = held_back(page)
    search_by(page, box, "client", "acme")
    search_by(page, box, "item" if route == "attention" else "name", "production")
    answer(page, held)
    by = "Item" if route == "attention" else "Name"
    expect(chip(page, f"{by}: production")).to_be_visible()
    expect(chip(page, "Client: acme")).to_be_visible()


def test_what_is_typed_while_a_search_loads_stays(page: Page, live_server, ui_world):
    box = start(page, live_server, ui_world, "environments?page_size=100")
    held = held_back(page)
    search_by(page, box, "client", "acme")
    box.fill("prod")
    answer(page, held)
    expect(chip(page, "Client: acme")).to_be_visible()
    page.wait_for_timeout(500)
    expect(box).to_have_value("prod")


# Where the box, its two buttons, its tags and the field are, and the free width after each line.
BOX = """() => {
  const field = document.querySelector('#list-search'), box = field.parentElement
  const r = (e) => { const b = e.getBoundingClientRect()
    return {top: b.top, bottom: b.bottom, left: b.left, right: b.right, height: b.height,
            width: b.width, middle: b.top + b.height / 2} }
  const style = getComputedStyle(box)
  return {box: r(box), field: r(field), glass: r(box.querySelector(':scope > svg')),
    arrow: r(box.querySelector(':scope > button')),
    tags: [...box.querySelectorAll('span:has(> button)')].map(r),
    crosses: [...box.querySelectorAll('span > button')].map(r),
    end: r(box).right - parseFloat(style.paddingRight),
    gap: parseFloat(style.columnGap)}
}"""
TERMS = "search=acme%0Aproduction&search_field=client__name,name"
TAGGED = {
    0: "",
    1: "search=acme&search_field=client__name",
    2: TERMS,
    5: f"{TERMS}&filter=production,staging&group_by=client",
}


@pytest.mark.parametrize("width", [1440, 1100, 375])
def test_the_search_box_holds_its_tags_in_whole_lines(page: Page, live_server, ui_world, width):
    page.set_viewport_size({"width": width, "height": 900})
    authenticate(page, live_server, ui_world["users"]["administrator"])
    heights = {}
    for number, address in TAGGED.items():
        page.goto(f"{live_server.url}/environments?{address}")
        field = page.get_by_role("combobox", name="Search this list")
        expect(field).to_be_visible(timeout=45000)
        expect(page.locator("#list-search ~ button, #list-search ~ * button").first).to_be_visible()
        expect(page.locator("[data-search-box] [data-cross]")).to_have_count(number)
        at = page.evaluate(BOX)
        box, tags = at["box"], at["tags"]
        heights[number] = box["height"]
        first = tags[0]["middle"] if tags else at["field"]["middle"]
        for still in ("glass", "arrow"):
            assert abs(at[still]["middle"] - first) <= 1, (number, still, at)
        if not tags:
            continue
        tag = tags[0]["height"]
        space = tags[0]["top"] - box["top"]
        assert space >= 2, (number, at)
        # every line is as high as a tag; the field is as high as the one-line box
        lines = sorted({round(item["middle"]) for item in [*tags, at["field"]]})
        for index, middle in enumerate(lines):
            top = box["top"] + space + index * (tag + space)
            assert abs(middle - (top + tag / 2)) <= 1, (number, "line", index, at)
        if width == 375 and number > 3:
            # a phone shows three lines of tags, the rest scrolls inside the box
            assert box["height"] <= space + 4 * (tag + space) + 1, (number, at)
            continue
        assert abs(box["height"] - (space + len(lines) * (tag + space))) <= 1, (number, at)
        assert at["field"]["right"] <= at["arrow"]["left"] + 1, (number, at)
        last = tags[-1]
        if at["field"]["middle"] - last["middle"] > 1:
            assert at["end"] - last["right"] - at["gap"] < 64, (number, "wrapped early", at)
        if width == 375:
            for target in [at["arrow"], *at["crosses"]]:
                assert min(target["width"], target["height"]) >= 44, (number, at)
    assert abs(heights[1] - heights[0]) < 0.5, heights


ALL = "All fields: "


@pytest.mark.parametrize(
    ("route", "width"), [("attention", 1440), ("environments", 1440), ("environments", 375)]
)
def test_every_search_is_a_tag(page: Page, live_server, ui_world, route, width):
    make_incident(environment=ui_world["prod"], subject="Acme is down")
    beta = Environment.objects.get(name="Beta ERP / Production")
    make_incident(environment=beta, subject="Beta is down")
    # an old link opens with its tag
    box = start(page, live_server, ui_world, f"{route}?page_size=100&search=beta", width)
    main = page.locator("main table")
    expect(chip(page, f"{ALL}beta")).to_be_visible()
    expect(box).to_have_value("")
    # a second word, by Enter: either of the two
    box.press_sequentially("acme")
    box.press("Enter")
    expect(chip(page, f"{ALL}acme")).to_be_visible()
    expect(box).to_have_value("")
    expect(main).to_contain_text("Acme")
    expect(main).to_contain_text("Beta")
    assert query(page)["search"] == ["beta\nacme"]
    both = page.url
    page.reload()
    expect(chip(page, f"{ALL}beta")).to_be_visible()
    expect(chip(page, f"{ALL}acme")).to_be_visible()
    expect(box).to_have_value("")
    # Backspace takes the last one, Back brings it
    box.press("Backspace")
    expect(chip(page, f"{ALL}acme")).to_have_count(0)
    expect(main).not_to_contain_text("Acme is down")
    page.go_back()
    expect(page).to_have_url(both)
    expect(chip(page, f"{ALL}acme")).to_be_visible()
    chip(page, f"{ALL}acme").click()
    expect(main).not_to_contain_text("Acme is down")
    # the suggestion makes the same tag, and a field's tag must match as well
    box.fill("is down" if route == "attention" else "production")
    page.get_by_role("button", name="Search all fields for:").click()
    expect(box).to_have_value("")
    search_by(page, box, "client", "zzz")
    expect(chip(page, "Client: zzz")).to_be_visible()
    expect(main).not_to_contain_text("Beta")
    chip(page, "Client: zzz").click()
    expect(main).to_contain_text("Beta")


def test_a_search_of_all_fields_stays_in_a_saved_filter(page: Page, live_server, ui_world):
    box = start(page, live_server, ui_world, "environments")
    box.fill("beta")
    box.press("Enter")
    expect(page.locator("main table tbody tr")).to_have_count(1)
    page.get_by_role("button", name="Search options").click()
    page.get_by_role("button", name="Save current search").click()
    page.get_by_label("Favourite name").fill("Beta")
    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_role("button", name="Beta", exact=True)).to_be_visible()
    page.goto(live_server.url + "/environments")
    page.get_by_role("button", name="Search options").click()
    page.get_by_role("button", name="Beta", exact=True).click()
    expect(page.get_by_role("button", name="Remove Beta", exact=True)).to_be_visible()
    expect(box).to_have_value("")
    expect(page.locator("main table tbody tr")).to_have_count(1)


def test_typing_goes_on_in_the_box_from_a_marked_suggestion(page: Page, live_server, ui_world):
    box = start(page, live_server, ui_world, "environments")
    box.click()
    box.press_sequentially("acme")
    marked = page.get_by_role("button", name="Search all fields for:")
    for key, value in (("x", "acmex"), ("Backspace", "acme"), ("Delete", "acme"), ("y", "acmey")):
        page.keyboard.press("ArrowDown")
        expect(marked).to_be_focused()
        page.keyboard.press(key)
        expect(box).to_be_focused()
        expect(box).to_have_value(value)


@LISTS
def test_the_tag_stands_while_the_answer_is_held(page: Page, live_server, ui_world, route):
    box = start(page, live_server, ui_world, f"{route}?page_size=100")
    rows = page.locator("main tbody")
    before = rows.inner_text()
    held = held_back(page)
    by = "Item" if route == "attention" else "Name"
    search_by(page, box, "client", "acme")
    expect(chip(page, "Client: acme")).to_be_visible(timeout=5000)
    assert rows.inner_text() == before
    box.press_sequentially("zzz")
    box.press("Enter")
    expect(chip(page, f"{ALL}zzz")).to_be_visible(timeout=5000)
    search_by(page, box, by.lower(), "production")
    expect(chip(page, f"{by}: production")).to_be_visible(timeout=5000)
    # one tag for each press, and the cross, on tags that have no answer yet
    box.press("Backspace")
    box.press("Backspace")
    expect(chip(page, f"{by}: production")).to_have_count(0, timeout=5000)
    expect(chip(page, f"{ALL}zzz")).to_have_count(0, timeout=5000)
    search_by(page, box, "client", "zzz")
    chip(page, "Client: zzz").click()
    expect(chip(page, "Client: zzz")).to_have_count(0, timeout=5000)
    box.press_sequentially("zzz")
    box.press("Enter")
    chip(page, f"{ALL}zzz").click()
    expect(chip(page, f"{ALL}zzz")).to_have_count(0, timeout=5000)
    answer(page, held)
    expect(chip(page, "Client: acme")).to_be_visible()
    expect(chip(page, f"{by}: production")).to_have_count(0)
    expect(page).to_have_url(re.compile(r"search=acme&"))


@LISTS
def test_a_search_that_fails_keeps_its_tag(page: Page, live_server, ui_world, route):
    box = start(page, live_server, ui_world, route)
    asked = re.compile(r"/api/v1/(attention|models/tenancy\.environment/)\?.*search=")
    page.route(asked, lambda request: request.fulfill(status=500, json={}))
    box.fill("acme")
    box.press("Enter")
    expect(
        page.get_by_text(re.compile("did not load|went wrong|[Cc]ould not")).first
    ).to_be_visible()
    expect(chip(page, f"{ALL}acme")).to_be_visible()


@pytest.mark.parametrize("route", ["attention", "environments"])
def test_two_short_tags_stay_on_one_line(page: Page, live_server, ui_world, route):
    words, fields = ("down", "client,label")
    if route == "environments":
        words, fields = ("erp", "client__name,project__name")
    start(page, live_server, ui_world, route)
    box = page.locator("#list-search").locator("xpath=..")
    plain = box.bounding_box()
    page.goto(f"{live_server.url}/{route}?search=acme%0A{words}&search_field={fields}")
    expect(box.locator(":scope > div > span")).to_have_count(2)
    tagged = box.bounding_box()
    assert plain and tagged and abs(plain["height"] - tagged["height"]) < 0.5, (plain, tagged)


@pytest.mark.parametrize("width", [1440, 1100])
def test_the_keyboard_reads_a_cut_item_whole(page: Page, live_server, ui_world, width):
    make_incident(environment=ui_world["prod"], subject=LONG)
    start(page, live_server, ui_world, "attention", width)
    link = page.locator("main tbody").get_by_role("link", name=re.compile("A very long"))
    expect(link).to_be_visible()
    cell = page.locator("main tbody td[data-column=label] > div").filter(
        has=page.get_by_role("link", name=re.compile("A very long"))
    )
    page.get_by_role("button", name="Search options").focus()
    for _ in range(30):
        page.keyboard.press("Tab")
        if page.evaluate("!!document.activeElement.closest('main tbody')"):
            break
    for _ in range(8):
        if link.evaluate("element => element === document.activeElement"):
            break
        page.keyboard.press("ArrowRight")
    expect(link).to_be_focused()
    tip = page.get_by_role("tooltip")
    expect(tip).to_contain_text(LONG.strip())
    # back to the row itself: its cut text shows too
    for _ in range(8):
        if page.evaluate("document.activeElement.matches('tr')"):
            break
        page.keyboard.press("ArrowLeft")
    assert page.evaluate("document.activeElement.matches('tr')")
    expect(tip).to_contain_text(LONG.strip())
    title = cell.get_attribute("title") or ""
    if cell.locator("small").count():
        assert "\n" in title and title.split("\n")[0].strip() == LONG.strip(), title
    page.keyboard.press("Escape")
    expect(tip).to_have_count(0)


def test_back_before_the_answer_takes_the_tag_away(page: Page, live_server, ui_world):
    box = start(page, live_server, ui_world, "environments")
    held_back(page)
    box.fill("acme")
    box.press("Enter")
    expect(chip(page, f"{ALL}acme")).to_be_visible()
    page.go_back()
    expect(chip(page, f"{ALL}acme")).to_have_count(0)


def test_the_tooltip_stays_on_a_row_the_arrows_scroll_to(page: Page, live_server, ui_world):
    for index in range(20):
        make_incident(environment=ui_world["envs"][index], subject=f"{LONG}{index:02}")
    start(page, live_server, ui_world, "attention", 1440, 500)
    page.get_by_role("button", name="Search options").focus()
    for _ in range(30):
        page.keyboard.press("Tab")
        if page.evaluate("!!document.activeElement.closest('main tbody')"):
            break
    for _ in range(15):
        page.keyboard.press("ArrowDown")
    assert page.evaluate("document.activeElement.matches('tr') && scrollY > 0")
    page.wait_for_timeout(600)
    expect(page.get_by_role("tooltip")).to_contain_text("A very long")


def test_a_search_saved_before_its_answer_is_saved_whole(page: Page, live_server, ui_world):
    box = start(page, live_server, ui_world, "environments")
    held = held_back(page)
    box.fill("beta")
    box.press("Enter")
    page.get_by_role("button", name="Search options").click()
    page.get_by_role("button", name="Save current search").click()
    page.get_by_label("Favourite name").fill("Beta")
    with page.expect_request(lambda request: request.method == "POST") as saved:
        page.get_by_role("button", name="Save", exact=True).click()
    assert (saved.value.post_data_json or {}).get("search") == "beta"
    answer(page, held)


def paint(page: Page, area: tuple[float, float, float, float]) -> bytes:
    x, y, width, height = area
    clip = FloatRect(x=x, y=y, width=width, height=height)
    return page.screenshot(clip=clip, animations="disabled")


@WIDTHS
def test_the_tint_and_ring_of_a_cross_stay_inside_its_tag(page: Page, live_server, ui_world, width):
    words = start(
        page, live_server, ui_world, "environments?search=acme&search_field=client__name", width
    )
    cross = chip(page, "Client: acme")
    tag = page.locator("#list-search").locator("xpath=../div/span").bounding_box()
    button = cross.bounding_box()
    assert tag and button
    left, wide = button["x"], button["width"]
    above = (left, button["y"], wide, tag["y"] - button["y"])
    under = tag["y"] + tag["height"]
    below = (left, under, wide, button["y"] + button["height"] - under)
    corner = (left + wide - 2, tag["y"], 2, 2)  # outside the round end
    outside = [area for area in (above, below, corner) if area[3] > 0]
    inside = (left, tag["y"], wide, tag["height"])
    page.mouse.move(1, 800)
    rest = [paint(page, area) for area in [*outside, inside]]
    cross.hover()
    page.wait_for_timeout(300)  # the hover's own transition
    pointed = [paint(page, area) for area in [*outside, inside]]
    page.mouse.move(1, 800)
    words.focus()
    page.keyboard.press("Shift+Tab")
    expect(cross).to_be_focused()
    words.blur()
    cross.focus()
    page.wait_for_timeout(300)
    ringed = [paint(page, area) for area in [*outside, inside]]
    for state, seen in (("hover", pointed), ("focus", ringed)):
        assert seen[-1] != rest[-1], state
        unchanged = [a == b for a, b in zip(seen[:-1], rest[:-1], strict=True)]
        assert all(unchanged), (state, unchanged, button, tag)


# the room for the words of the field against the words of its placeholder
PLACEHOLDER = """() => {
  const field = document.querySelector('#list-search'), style = getComputedStyle(field)
  const pen = document.createElement('canvas').getContext('2d')
  pen.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`
  return {room: field.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight),
    words: pen.measureText(field.placeholder).width}
}"""


@pytest.mark.parametrize("address", ["", "?search=acme&search_field=client__name"])
def test_the_placeholder_is_whole_on_a_phone(page: Page, live_server, ui_world, address):
    start(page, live_server, ui_world, f"environments{address}", 375)
    at = page.evaluate(PLACEHOLDER)
    assert at["room"] >= at["words"], at


def test_two_tags_and_the_field_stand_in_one_line(page: Page, live_server, ui_world):
    address = "environments?search=staging%0Aacme&search_field=%2Cclient__name"
    start(page, live_server, ui_world, address)
    expect(chip(page, "All fields: staging")).to_be_visible()
    at = page.evaluate(BOX)
    tags = at["tags"]
    need = tags[0]["width"] + tags[1]["width"] + 2 * at["gap"] + 64  # the field's smallest width
    room = at["end"] - tags[0]["left"]
    print(f"one line: room {room:.1f}, need {need:.1f}, box {at['box']['width']:.1f}")
    assert abs(at["field"]["middle"] - tags[0]["middle"]) <= 1, (room, need, at)
