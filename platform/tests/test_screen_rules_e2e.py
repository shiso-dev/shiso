"""One walk over every page, mode and dialog of the inventory at the three desktop widths, with the
rules of screen_rules.py measured in one visit. A new page or add-on is walked by itself."""

from functools import partial
from typing import Any

import pytest
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Locator, Page, expect

from base.tenancy.models import ClientContact, Environment
from base.tests.outbox_helpers import committed
from base.view_engine.registry import declarations

from .screen_rules import (
    STILL_JS,
    Finding,
    Known,
    Place,
    jumps,
    lines,
    measure,
    moved,
    places,
)
from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled
from .test_u5c3a_e2e import found as found
from .test_u5r2a_e2e import inject, open_surface
from .test_web_e2e import page as page
from .walk_inventory import inventory

pytestmark = [pytest.mark.e2e, committed]
WIDTHS = (1280, 1440, 1800)

# Faults on today's pages, each with its reason. The walk fails when one of them is gone, so a
# repair takes its line away.
KNOWN: list[Known] = []


def app_names(page: Page, live_server: Any) -> list[str]:
    menus = page.request.get(live_server.url + "/api/v1/navigation?version=2").json()
    # Attention stands in the same list, but is a button with a bell at the end of the header
    return [
        app["label"] for app in menus["apps"] if app["items"][0]["action"].get("tag") != "attention"
    ]


def verdict(faults: dict[Finding, list[str]], known: list[Known]) -> list[str]:
    """The lines of a failed walk: faults not in the list, and lines of the list that are gone."""
    listed = {(k.rule, k.surface, k.element) for k in known}
    out = [
        f"{' | '.join(key)}: {'; '.join(dict.fromkeys(texts))}"
        for key, texts in faults.items()
        if key not in listed
    ]
    return out + [f"gone, take it out of KNOWN: {key}" for key in sorted(listed - faults.keys())]


def edit_record(page: Page) -> None:
    page.get_by_role("button", name="Edit", exact=True).click()
    page.locator(
        "main article :is(input, textarea, [role=combobox], button[aria-haspopup])"
    ).first.wait_for()
    page.evaluate(STILL_JS)


def at_every_width(page: Page, apps: list[str]) -> dict[Finding, list[int]]:
    seen: dict[Finding, list[int]] = {}
    for width in WIDTHS:
        page.set_viewport_size({"width": width, "height": 900})
        for finding in measure(page, apps):
            seen.setdefault(finding, []).append(width)
    return seen


def places_at_every_width(page: Page, widths: tuple[int, ...] = WIDTHS) -> list[list[Place]]:
    found = []
    for width in widths:
        page.set_viewport_size({"width": width, "height": 900})
        page.evaluate(STILL_JS)
        found.append(places(page))
    return found


def views_of(page: Page, live_server: Any, route: str) -> dict[str, Any]:
    """The views the server declares for the model whose pages stand at `route`."""
    model = next(d.model for d in declarations().values() if d.route == route).lower()
    views: dict[str, Any] = page.request.get(f"{live_server.url}/api/v1/views/{model}").json()
    return views


def conditional(page: Page, live_server: Any, route: str) -> set[str]:
    """The names, as `places` gives them, of what the form at `route` shows on a condition."""
    form = views_of(page, live_server, route)["form"]
    found: set[str] = set()

    def walk(node: dict[str, Any], under: bool) -> None:
        under = under or "visible" in node
        if under and (label := node.get("label")):
            found.update((label, f"heading {label}", f"tab {label}"))
        for child in node.get("children", []):
            walk(child, under)

    walk(form, False)
    return found


def without(found: list[Place], names: set[str]) -> list[Place]:
    # the height and the badge of a field go with the field
    return [
        p for p in found if p[0].removeprefix("height of ").removeprefix("badge of ") not in names
    ]


def only_saved(page: Page, live_server: Any, route: str) -> set[str]:
    """The names of what only a saved record collects: the fields nobody fills in and the tabs in
    which nothing can be entered, or only values of a record's own. New has no row and no tab for
    them."""
    form = views_of(page, live_server, route)["form"]
    found: set[str] = set()

    def walk(node: dict[str, Any]) -> bool:
        inputs = [walk(child) for child in node.get("children", [])]
        entered = any(inputs) or ("input" in node and "setting" not in node)
        if not entered and (label := node.get("label")):
            found.update((label, f"heading {label}", f"tab {label}"))
        return entered

    walk(form)
    return found


# A record that is not saved has no line about live work above it and no lines in its tables.
NOT_ON_NEW = (
    "height of the page top",
    "height of the messages card",
    "table ",
    "column ",
    "badge ",
    "corners of ",  # of the tables
)


def compare_modes(
    page: Page,
    live_server: Any,
    surface: Any,
    faults: dict[Finding, list[str]],
    widths: tuple[int, ...] = WIDTHS,
    healthy: str | None = None,
) -> None:
    """A record's form is the same form in reading, editing and New (decisions 0122, 0223).
    `healthy` is the address of a record without a problem, which New is then compared with: the
    line under the name of a record with one is content, not part of the form."""
    reading = places_at_every_width(page, widths)
    others = {}
    edit = page.get_by_role("button", name="Edit", exact=True)
    if edit.count() == 1 and edit.is_enabled():
        edit_record(page)
        others["editing"] = places_at_every_width(page, widths)
        apps = app_names(page, live_server)
        for (rule, element, text), seen_at in at_every_width(page, apps).items():
            key = (rule, surface.name.removesuffix("form") + "editing", element)
            faults.setdefault(key, []).append(f"{text} at {seen_at}")
    route = surface.route.split("?")[0].rsplit("/", 1)[0]
    unwell = reading
    if healthy:
        page.goto(f"{live_server.url}{healthy}")
        settled(page)
        unwell, reading = reading, places_at_every_width(page, widths)
    # only a record that may be created has a New page
    if views_of(page, live_server, route)["create"]["allowed"]:
        page.goto(f"{live_server.url}{route}/new")
        settled(page)
        if page.get_by_role("button", name="Discard changes").count():
            others["New"] = places_at_every_width(page, widths)
    # what has a condition of its own is judged by it: a kind not chosen yet, a record not saved
    own = conditional(page, live_server, route) if "New" in others else set()
    saved = only_saved(page, live_server, route) if "New" in others else set()
    for mode, there in others.items():
        compared = reading if mode == "New" else unwell
        for width, before, now in zip(widths, compared, there, strict=True):
            if mode == "New":
                before, now = without(before, own), without(now, own)
                gone = saved - {p[0] for p in now}
                if not any(p[0].startswith("tab ") for p in now):
                    gone |= {"the tab bar"}
                before = without(before, gone)
                before = [p for p in before if not p[0].startswith(NOT_ON_NEW)]
                now = [p for p in now if not p[0].startswith(NOT_ON_NEW)]
                if before[0] != now[0]:
                    # a record opened beside a side list is narrower than New, which has none:
                    # what stands where is not to compare, what stands there is
                    before, now = ([(p[0], 0.0, 0.0) for p in found] for found in (before, now))
            for rule, element, text in moved(before, now, mode):
                faults.setdefault((rule, surface.name, element), []).append(f"{text} at {width}")


def test_every_page_keeps_the_rules_of_the_screens(page, live_server, ui_world, found):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    prod = ui_world["prod"]
    ui_world["spare"] = Environment.objects.create(
        project=prod.project, client=prod.client, name="Acme ERP / Spare", kind="development"
    )
    # a client with a person: an empty table swaps one line for another and hides what Edit adds
    ClientContact.objects.create(client=prod.client, name="Layla Haddad", email="layla@acme.test")
    apps = app_names(page, live_server)
    faults: dict[tuple[str, str, str], list[str]] = {}
    skipped: list[str] = []

    def look_at(surface: str) -> None:
        for (rule, element, text), widths in at_every_width(page, apps).items():
            # the header is one part of every page: its fault is told once
            where = "*" if rule == "mark" else surface
            faults.setdefault((rule, where, element), []).append(f"{text} at {widths}")

    def walk(surface: Any) -> None:
        if surface.mode == "edit":
            return  # its page is walked below, from the reading page of a record one may edit
        page.set_viewport_size({"width": WIDTHS[0], "height": 900})
        if surface.mode == "account":
            page.goto(live_server.url + surface.route)
            look_at(surface.name)
            return
        status = open_surface(page, live_server, surface, ui_world)
        if status != "ok":
            skipped.append(f"{surface.name}: {status}")
            return
        look_at(surface.name)
        row = page.locator("main tbody tr a, main [data-grid=cards] li a").first
        if surface.name.endswith(":list") and row.count():
            row.click()  # a record reached from its list has the page buttons
            page.wait_for_function(
                "path => location.pathname !== path", arg=surface.route.split("?")[0]
            )
            settled(page)
            look_at(surface.name.removesuffix("list") + "opened")
        if surface.name.endswith(":form"):
            compare_modes(page, live_server, surface, faults)

    for surface in inventory(page, live_server):
        try:
            walk(surface)
        # a page that does not load is one fault more, and the walk goes on to the next
        except (AssertionError, PlaywrightError) as error:
            said = str(error).strip().splitlines()[0]
            faults.setdefault(("loads", surface.name, page.url), []).append(said)
    lines = verdict(faults, KNOWN)
    assert not lines, (
        f"{len(lines)} faults\n" + "\n".join(lines) + "\nnot walked:\n" + "\n".join(skipped)
    )


FORM, LIST = "/environments/{env}?view=form", "/projects?view=list"
# the form being edited, and a record opened from its list, which has the page buttons
EDIT, OPENED = FORM + "#edit", LIST + "#opened"
PAGER = '[role=group][aria-label="Records in this list"]'
# One deliberate break for each thing a rule can tell: page, broken style (BAR is the list's bar),
# the rule that must find it and words of that finding.
BREAKS = [
    (EDIT, "dl { grid-template-columns: 150px 900px !important }", "width", "columns ("),
    (
        EDIT,
        "dd input { inline-size: 130% !important; max-inline-size: none !important }",
        "width",
        "in a cell of",
    ),
    (FORM, "dl { column-gap: 60px !important }", "label", "after the label cell"),
    (FORM, "dl { grid-template-columns: 500px 300px !important }", "label", "wide, more than"),
    (
        FORM,
        "dl > dd:nth-of-type(2) { margin-inline-start: 20px !important }",
        "label",
        "others of the column",
    ),
    (FORM, "dl > :nth-child(-n+2) { visibility: hidden }", "row", "without a label"),
    (FORM, "article { margin-inline-start: 12px !important }", "edge", "the sheet at"),
    (
        FORM,
        "article > :first-child { transform: scaleX(2); transform-origin: left }",
        "edge",
        "the sheet ends",
    ),
    (LIST, "[data-page-frame] { padding-inline-start: 9px }", "edge", "the top starts"),
    (LIST, "BAR { padding-inline-end: 9px !important }", "edge", "the bar ends"),
    (LIST, "tbody td { padding-inline-start: 24px !important }", "edge", "the head starts"),
    (LIST, "tbody td { padding-inline-end: 24px !important }", "edge", "the head ends"),
    (LIST, "BAR [aria-label=View] { order: -1 }", "slot", "the view buttons is not after"),
    (LIST, "BAR [aria-label=View] { translate: 0 6px }", "slot", "the view buttons is not level"),
    (LIST, "BAR input { display: none }", "slot", "no search"),
    (
        LIST,
        "BAR [role=group]:has(button[aria-label^=Next]) { display: none !important }",
        "slot",
        "no page buttons",
    ),
    (
        LIST,
        "#record-actions button { translate: 0 9px }",
        "slot",
        "title row the gear is not level",
    ),
    (LIST, "#record-actions { order: -1 }", "slot", "title row the gear is not after"),
    (OPENED, PAGER + " { translate: -30px 0 }", "slot", "the page buttons end at"),
    (LIST, "header [data-image-slot] { display: block !important }", "mark", "beside the logo"),
    # the columns have widths of their own, which no style of the table's width gets under
    (LIST, "table { transform: scaleX(0.9); transform-origin: left }", "fill", "the table ends"),
    (
        LIST,
        "table { border-collapse: separate !important; border-spacing: 20px 0 }",
        "fill",
        "the columns end",
    ),
    (LIST, "BAR { background: white !important }", "ground", "the search and pages"),
    (LIST, "[data-page-frame] { background: white !important }", "ground", "the content"),
    (FORM, "[data-page-frame] { background: white !important }", "ground", "the sheet"),
    (
        LIST,
        "@keyframes sway { to { translate: 20px } } h1 { animation: sway 0.1s infinite alternate }",
        "still",
        "never stands still",
    ),
]


def open_page(page: Page, live_server: Any, route: str, env: int) -> None:
    address, _, mode = route.replace("{env}", str(env)).partition("#")
    page.goto(live_server.url + address)
    settled(page)
    page.set_viewport_size({"width": 1440, "height": 900})
    if mode == "edit":
        edit_record(page)
    if mode == "opened":
        page.locator("main tbody tr a").first.click()
        page.locator(PAGER).wait_for()
        settled(page)


def test_each_rule_finds_its_break(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    apps = app_names(page, live_server)
    missed = []

    def told(rule: str) -> set[str]:
        return {
            f"{element} {text}" for found, element, text in measure(page, apps) if found == rule
        }

    for route, css, rule, words in BREAKS:
        open_page(page, live_server, route, ui_world["envs"][0].pk)
        before = told(rule)
        inject(page, css.replace("BAR", "[aria-label='List search and pages']"))
        if not any(words in finding for finding in told(rule) - before):
            missed.append(f"{rule}, {words}: {css}")
    open_page(page, live_server, OPENED, ui_world["envs"][0].pk)
    page.locator(PAGER).evaluate("pager => document.querySelector('main').append(pager)")
    if not any("outside the top" in finding for finding in told("slot")):
        missed.append("slot: page buttons moved out of the top")
    open_page(page, live_server, LIST, ui_world["envs"][0].pk)
    page.evaluate(
        "names => { const link = [...document.querySelectorAll('header a, header button')].find("
        "e => !e.closest('nav') && names.includes(e.innerText.trim()));"
        " const icon = document.querySelector('main svg').cloneNode(true);"
        " icon.setAttribute('width', 16); icon.setAttribute('height', 16); link.prepend(icon); }",
        apps,
    )
    if ("mark", "app name") not in {(f[0], f[1]) for f in measure(page, apps)}:
        missed.append("mark: an icon before the app's name")
    assert not missed, "\n".join(missed)


def test_a_label_that_edit_moves_is_found_on_a_page(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(f"{live_server.url}/environments/{ui_world['envs'][0].pk}?view=form")
    settled(page)
    page.evaluate(STILL_JS)
    reading = places(page)
    edit_record(page)
    assert moved(reading, places(page)) == []
    inject(page, "main article dl > dt { margin-inline-start: 8px !important }")
    assert moved(reading, places(page)), "a moved label is not found"
    inject(page, "main article { margin-block-start: -24px !important }")
    assert "height of the page top" in [element for _, element, _ in moved(reading, places(page))]


def test_a_field_and_a_button_have_one_line_in_every_state(page, live_server, ui_world):
    """Every kind of field and button is on the components page; a form and the sign-in page show
    the ones that page cannot."""
    seen: list[str] = []

    def look_at(name: str) -> None:
        seen.extend(f"{name}: {element}: {text}" for _, element, text in lines(page))

    page.goto(live_server.url + "/accounts/login/")
    look_at("sign-in")
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(live_server.url + "/design/components")
    settled(page)
    look_at("components")
    page.goto(f"{live_server.url}/environments/{ui_world['envs'][0].pk}?view=form")
    settled(page)
    edit_record(page)
    look_at("form")
    assert not seen, "\n".join(seen)
    for css, words in (
        ("input { border: 1px solid black !important }", "no border colour"),
        ("input { outline: 1px solid var(--border) !important }", "lines on one side"),
        ("button { box-shadow: 0 0 0 5px blue !important }", "of 5px"),
    ):
        page.goto(live_server.url + "/design/components")
        settled(page)
        inject(page, css)
        assert any(words in text for _, _, text in lines(page)), f"not found: {css}"


def open_tab(page: Page, tab: Locator) -> None:
    tab.click()
    settled(page)


def test_nothing_jumps_when_the_tab_changes(page, live_server, ui_world, found):
    """Every tab of every record, and every page of the settings, which are tabs too."""
    authenticate(page, live_server, ui_world["users"]["administrator"])
    records = [s for s in inventory(page, live_server) if s.name.endswith(":form")]
    # tall, so that a shorter tab does not scroll the page by itself
    page.set_viewport_size({"width": 1440, "height": 3000})
    seen: list[str] = []
    walked = 0
    for name, route in [("settings", "/access"), *((s.name, s.route) for s in records)]:
        page.goto(live_server.url + route)
        settled(page)
        # a field above the tabs may still be on its way: that is no change of the tab
        expect(page.locator("main [data-pending]")).to_have_count(0)
        page.evaluate(STILL_JS)
        tabs = page.locator("main [role=tablist]").first.get_by_role("tab")
        if page.locator("main [role=tablist]").count() == 0:
            continue
        for index in [*range(1, tabs.count()), 0]:
            tab = tabs.nth(index)
            label = tab.inner_text()
            moves = jumps(page, partial(open_tab, page, tab))
            seen += [f"{name}, to {label}: {what}: {text}" for _, what, text in moves]
            walked += 1
    assert walked > 10, "the walk found no tabs"
    assert not seen, "\n".join(seen)
    page.goto(live_server.url + "/access")
    settled(page)
    # room after the chosen tab moves its neighbours, in a row of tabs and in a list of them
    inject(page, "[role=tab][aria-selected=true] { margin: 0 30px 30px 0 !important }")
    tab = page.locator("main").get_by_role("tab").nth(1)
    inject(
        page,
        "main:has([role=tab]:nth-child(2)[aria-selected=true]) [data-page-frame]"
        " { margin-block-start: 10px !important }",
    )
    followed = {element for _, element, _ in jumps(page, partial(open_tab, page, tab))}
    assert "the top of the page" in followed, f"not found: {followed}"
    assert any(element.startswith("the tab ") for element in followed), f"not found: {followed}"


def test_a_moved_label_is_found():
    assert moved([("the sheet", 24, 164)], [("the sheet", 24, 124)])
    reading = [("Client", 16, 100), ("Type", 16, 100)]
    # both directions: a field only editing shows, and a tab New is missing
    assert moved(reading, [*reading, ("Added", 16, 100)]), "a field that appears is not found"
    assert moved([*reading, ("tab Logs", 90, 80)], reading, "New"), "a missing tab is not found"
    assert moved(reading, reading) == []
    assert moved(reading, reading[::-1]) and moved(reading, reading[:1])
    assert moved(reading, [("Client", 16, 130), ("Type", 16, 100)])
    assert moved(reading, [("Client", 16, 101), ("Type", 16, 100)]), "one pixel is not found"


def test_a_fault_that_is_gone_fails_the_walk():
    there = [Known("edge", "a:list", "A", "why")]
    assert verdict({("edge", "a:list", "A"): ["x"]}, there) == []
    assert verdict({}, there) == ["gone, take it out of KNOWN: ('edge', 'a:list', 'A')"]
    assert verdict({("fill", "b:list", "B"): ["y", "y"]}, []) == ["fill | b:list | B: y"]
