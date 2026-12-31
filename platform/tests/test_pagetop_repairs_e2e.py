"""Repairs after the user review: the search window, a list's top row, the record's head, record
fields and the view buttons."""

from typing import Any

import pytest
from playwright.sync_api import expect

from base.tenancy.models import Client, Project
from base.tests.outbox_helpers import committed
from monitoring.tests.alerts_helpers import make_incident

from .test_pagetop_e2e import bar, box, middle, open_page
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled
from .test_web_e2e import axe
from .test_web_e2e import page as page  # noqa: PLC0414

pytestmark = [pytest.mark.e2e, committed]


@pytest.fixture(autouse=True)
def browser_errors(page):
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    yield errors
    assert [e for e in errors if "ViewTransition opt-in disabled" not in e] == []


NAMES = [
    "Al Noor International Trading",
    "Casa Verde Hospitality Group",
    "Delta Pharmaceutical Supplies",
    "Evergreen Sustainable Farming",
]
# the first column's cells whose text is cut
CUT = """nodes => nodes.filter(n => [n, ...n.querySelectorAll('*')]
  .some(e => e.scrollWidth > e.clientWidth)).map(n => n.textContent)"""


def clients() -> None:
    for index, name in enumerate(NAMES):
        Client.objects.create(
            name=name,
            slug=name.lower().replace(" ", "-"),
            email=f"accounts.payable@{name.split()[0].lower()}-example.com",
            phone=f"+44 20 7946 09{index:02}",
        )


def search_more(page: Any, field: str) -> Any:
    page.get_by_role("combobox", name=field, exact=True).click()
    page.get_by_role("option", name="Search more…").click()
    window = page.get_by_role("dialog", name=f"Search: {field}")
    expect(window.locator("tbody tr").first).to_be_visible()
    page.evaluate("Promise.all(document.getAnimations().map(a => a.finished))")
    return window


@pytest.mark.parametrize("width", [1280, 1440, 1800])
@pytest.mark.parametrize(
    "path,field", [("/projects/new", "Client"), ("/environments/new", "Project")]
)
def test_search_more_shows_names_in_full(page, live_server, ui_world, path, field, width):
    clients()
    for client in Client.objects.filter(name__in=NAMES):
        Project.objects.create(name=f"{client.name} website", client=client)
    open_page(page, live_server, ui_world, path, width)
    window = search_more(page, field)
    cells = window.locator("tbody tr td:first-child > *")
    assert cells.count() >= 4
    assert cells.evaluate_all(CUT) == []


def test_search_more_does_not_jump_while_one_types(page, live_server, ui_world):
    clients()
    open_page(page, live_server, ui_world, "/projects/new")
    window = search_more(page, "Client")
    search = window.get_by_role("searchbox")

    def place() -> tuple[float, ...]:
        one, two = box(window), box(search)
        return (one["x"], one["y"], one["width"], two["x"], two["y"])

    before = place()
    for words, rows in (("casa", 1), ("zzzz", 0)):
        search.fill(words)
        if rows:
            expect(window.locator("tbody tr")).to_have_count(rows)
        else:
            expect(window.get_by_role("link")).to_have_count(0)
        assert place() == before, words


@pytest.mark.parametrize("width", [1800, 1440, 1280, 1024])
def test_the_top_row_stays_when_filters_need_a_second_line(page, live_server, ui_world, width):
    chips = "&archived=1&group_by=client"

    def places(query: str) -> dict[str, tuple[float, float]]:
        page.goto(f"{live_server.url}/projects?view=list{query}")
        settled(page)
        page.locator("main h1").evaluate("e => e.textContent = 'Projects of every client of ours'")
        # a second button beside New
        page.locator("#record-buttons").evaluate(
            "e => e.append(e.querySelector('button').cloneNode(true))"
        )
        # the pager ends at its place: how wide it is follows the number of rows it counts
        end = {"pager": "right", "views": "x", "new": "x", "title": "x"}
        if query:  # more chips than one line of the box holds
            page.locator("[data-search-box] span:has(> [data-cross])").first.evaluate(
                "chip => { for (let i = 0; i < 6; i++) chip.after(chip.cloneNode(true)) }"
            )
        return {n: (part[end[n]], part["y"]) for n, part in bar(page).items() if n != "search"}

    open_page(page, live_server, ui_world, "/projects?view=list", width)
    plain = places("")
    field = page.locator("div:has(> #list-search)")
    one_line = box(field)
    filtered = places(chips)
    assert filtered == plain
    search = box(field)
    assert search["height"] > one_line["height"], "the filters no longer need a second line"
    assert (search["x"], search["y"]) == (one_line["x"], one_line["y"])
    assert search["bottom"] <= box(page.locator("[data-page-frame]"))["bottom"]


# the link, the ring round its letters and whether it is what one hits 23px above its lower edge
LINK = """a => { const r = a.getBoundingClientRect(), ring = getComputedStyle(a.firstElementChild);
  return { height: r.height,
    top: a.contains(document.elementFromPoint(r.x + r.width / 2, r.bottom - 23)),
    ring: ring.outlineStyle, offset: parseFloat(ring.outlineOffset) } }"""


@pytest.mark.parametrize("width", [1280, 375])
def test_the_parent_link_is_easy_to_hit_and_the_gear_follows_the_name(
    page, live_server, ui_world, width
):
    env = ui_world["prod"]
    env.name = "bulk_a"
    env.save()
    path = f"/projects/{env.project_id}?view=workspace&child={env.pk}"
    open_page(page, live_server, ui_world, path, width)
    crumbs = page.get_by_role("navigation", name="Breadcrumb")
    link = crumbs.get_by_role("link")
    page.keyboard.press("Tab")
    link.focus()
    seen = link.evaluate(LINK)
    assert seen["height"] >= 24 and seen["top"], seen
    assert seen["ring"] == "solid" and seen["offset"] >= 0, seen
    name = box(crumbs.locator("[aria-current=page]"))
    gear = box(crumbs.get_by_role("button", name="Record actions"))
    assert 0 <= gear["x"] - name["right"] <= 12, (name, gear)
    axe(page)


@pytest.mark.parametrize("width", [1280, 375])
def test_save_and_discard_stand_where_edit_stood(page, live_server, ui_world, width):
    open_page(page, live_server, ui_world, f"/projects/{ui_world['prod'].project_id}", width)
    was = box(page.get_by_role("button", name="Edit", exact=True))
    page.get_by_role("button", name="Edit", exact=True).click()
    name = page.get_by_role("textbox", name="Name", exact=True)
    name.fill("Acme ERP changed")
    buttons = [
        page.get_by_role("button", name=label, exact=True)
        for label in ("Save changes", "Discard changes")
    ]
    save, discard = [box(button) for button in buttons]
    assert abs(save["x"] - was["x"]) < 1 and abs(middle(save) - middle(was)) < 1, (was, save)
    assert abs(middle(discard) - middle(save)) < 1 and discard["x"] > save["x"], (save, discard)


def test_a_record_field_that_finds_nothing_says_so_and_offers_more(page, live_server, ui_world):
    open_page(page, live_server, ui_world, "/projects/new")
    page.get_by_role("combobox", name="Client", exact=True).fill("zzzz")
    expect(page.get_by_text("No client matches zzzz")).to_be_visible()
    expect(page.get_by_role("option", name="Search more…")).to_be_visible()


@pytest.mark.parametrize("key", ["Tab", "Enter"])
def test_a_name_typed_and_not_picked_is_taken(page, live_server, ui_world, key):
    open_page(page, live_server, ui_world, "/projects/new")
    field = page.get_by_role("combobox", name="Client", exact=True)
    # no wait before the key: the choices have not arrived when it is pressed
    with page.expect_response(lambda r: "search=Beta" in r.url):
        field.fill("Beta Foods")
        field.press(key)
    expect(field).to_have_value("Beta Foods")
    page.get_by_role("textbox", name="Name", exact=True).fill("Typed client")
    page.get_by_role("button", name="Save changes", exact=True).click()
    page.wait_for_url("**/projects/*?*")
    assert Project.objects.get(name="Typed client").client.name == "Beta Foods"


def test_the_first_match_is_marked_and_taken(page, live_server, ui_world):
    open_page(page, live_server, ui_world, "/projects/new")
    field = page.get_by_role("combobox", name="Client", exact=True)
    field.fill("Bet")
    expect(page.get_by_role("option", name="Beta Foods")).to_have_attribute("data-focused", "true")
    field.press("Tab")
    expect(field).to_have_value("Beta Foods")


def test_nothing_matched_keeps_the_words_and_saving_is_refused_there(
    page, live_server, ui_world, browser_errors
):
    open_page(page, live_server, ui_world, "/projects/new")
    field = page.get_by_role("combobox", name="Client", exact=True)
    field.fill("zzzz")
    field.press("Tab")
    page.get_by_role("textbox", name="Name", exact=True).fill("No client")
    expect(page.get_by_text("Choose one from the list.")).to_be_visible()
    page.get_by_role("button", name="Save changes", exact=True).click()
    expect(field).to_be_focused()
    expect(field).to_have_value("zzzz")


@pytest.mark.parametrize("path", ["/projects", "/clients", "/operations"])
def test_the_view_buttons_have_one_order(page, live_server, ui_world, path):
    open_page(page, live_server, ui_world, path)
    buttons = page.get_by_role("group", name="View").get_by_role("button")
    expect(buttons.first).to_have_attribute("aria-label", "List")
    expect(buttons.last).to_have_attribute("aria-label", "Cards")


def test_free_width_goes_to_the_name_that_is_cut(page, live_server, ui_world):
    make_incident(
        environment=ui_world["prod"],
        subject="Odoo of Acme ERP / Production restarted five times in one day and fills the disk",
    )
    open_page(page, live_server, ui_world, "/incidents?view=list")
    cells = page.locator("tbody tr td:first-child > *")
    expect(cells).to_have_count(1)
    assert cells.evaluate_all(CUT) == []


def test_search_more_by_keyboard_takes_nothing_by_itself(page, live_server, ui_world):
    open_page(page, live_server, ui_world, "/projects/new")
    field = page.get_by_role("combobox", name="Client", exact=True)
    for _ in range(2):  # the second time its window is already loaded
        field.fill("Bet")
        expect(page.get_by_role("option", name="Beta Foods")).to_have_attribute(
            "data-focused", "true"
        )
        field.press("ArrowDown")
        field.press("Enter")
        window = page.get_by_role("dialog", name="Search: Client")
        expect(window.locator("tbody tr")).to_have_count(1)
        window.get_by_role("button", name="Close").click()
        expect(window).to_have_count(0)
        expect(field).to_have_value("")
