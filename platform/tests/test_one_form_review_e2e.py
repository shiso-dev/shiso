# ruff: noqa: E501 (the measures in the page are JavaScript)
"""What the user review of the one form found (decisions 0122, 0223): no label without a value
that nobody can fill in there, the same head with any name, nothing typed lost by Escape."""

import base64
import json
import re
from datetime import timedelta
from functools import partial
from typing import Any

import pytest
from django.utils import timezone
from playwright.sync_api import Page, Route, expect
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from base.tenancy.models import Client, ClientContact, Environment, Project
from base.tests.outbox_helpers import committed
from base.view_engine.registry import declarations
from monitoring.models import MaintenanceWindow

from .screen_rules import places
from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]

LONG = "Al Noor International Trading, Contracting and Industrial Services Company LLC"

# every visible label of the form whose value cell holds no word and no control
EMPTY_JS = r"""() => [...document.querySelectorAll('main article dt')].filter(dt => {
  const dd = dt.nextElementSibling;
  if (!dd || !dt.getClientRects().length || getComputedStyle(dt).visibility === 'hidden') return false;
  return !dd.innerText.trim() && !dd.querySelector('input, textarea, button, svg, img, a, table');
}).map(dt => dt.textContent.trim())"""


@pytest.fixture
def signed_in(page: Page, live_server: Any, ui_world: dict[str, Any]) -> Page:
    authenticate(page, live_server, ui_world["users"]["administrator"])
    return page


def go(page: Page, live_server: Any, route: str, width: int = 1440) -> None:
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(live_server.url + route)
    page.locator("main article[data-record-sheet]").wait_for()
    settled(page)


def edit(page: Page) -> None:
    page.get_by_role("button", name="Edit", exact=True).click()
    page.get_by_role("button", name="Discard changes").wait_for()
    page.wait_for_load_state("networkidle")
    page.evaluate("() => document.fonts.ready")


def top(page: Page, selector: str) -> float:
    return float(page.locator(selector).first.evaluate("e => e.getBoundingClientRect().top"))


def minimal(
    page: Page, live_server: Any, declaration: Any
) -> tuple[dict[str, Any], set[str]] | None:
    """A record with as little as possible: every field of the form is null, and what the server
    never sends back is not there at all. Blocks have captions of their own and are left out."""
    model = declaration.model.lower()
    views = page.request.get(f"{live_server.url}/api/v1/views/{model}").json()
    if not views.get("form"):
        return None
    record: dict[str, Any] = {"id": 1}
    fillable: set[str] = set()

    def walk(node: dict[str, Any]) -> None:
        kind = node.get("input", {}).get("type")
        if node.get("field") and not node.get("block") and kind != "password":
            record.setdefault(node["field"], None)
        if kind and kind != "password":
            fillable.add(node["label"])
        for child in node.get("children", []):
            walk(child)

    walk(views["form"])
    record[views["form"].get("title") or "name"] = "Bare record"
    record["id"] = 1
    record["actions"] = {"edit": {"allowed": True}}
    return record, fillable


def answer(body: str, route: Route) -> None:
    route.fulfill(body=body, content_type="application/json")


def labels_without_value(page: Page) -> list[str]:
    found = list(page.evaluate(EMPTY_JS))
    tabs = page.locator("main article [role=tab]")
    for index in range(tabs.count()):
        tabs.nth(index).click()
        found += page.evaluate(EMPTY_JS)
    return found


def test_no_declared_form_has_a_label_without_a_value(signed_in, live_server):
    page = signed_in
    faults, walked = [], 0
    # a side request for the record that does not exist may say so in a window, at any moment
    window = page.get_by_role("dialog").last
    close = window.get_by_role("button", name="Close").first
    page.add_locator_handler(window, lambda _: close.click(), no_wait_after=True)
    for declaration in declarations().values():
        # these have no page of their own: the address opens the server (decision 0127)
        if declaration.model in ("discovery.Resource", "discovery.Candidate"):
            continue
        found = minimal(page, live_server, declaration)
        if found is None:
            continue
        record, fillable = found
        walked += 1
        body = json.dumps(record)
        # the record itself, with whatever the page asks of it in the address
        url = re.compile(
            re.escape(f"{live_server.url}{declaration.endpoint.rstrip('/')}/1") + r"/?(\?.*)?$"
        )
        missing: list[str] = []
        page.on("response", lambda r, seen=missing: r.status == 404 and seen.append(r.url))
        page.route(url, partial(answer, body))
        page.set_viewport_size({"width": 1440, "height": 900})
        page.goto(f"{live_server.url}{declaration.route}/1?view=form")
        try:
            page.locator("main article[data-record-sheet]").wait_for(timeout=15000)
        except PlaywrightTimeout:
            faults.append(f"{declaration.model}: no form drawn, not found: {sorted(set(missing))}")
            page.unroute(url)
            continue
        # what a person may fill in keeps its empty row while read too (decision 0223)
        faults += [
            f"{declaration.model} reading: {x}"
            for x in labels_without_value(page)
            if x.removesuffix("*").strip() not in fillable
        ]
        # anew: a tab that asks for more than the record can leave a window open
        page.goto(f"{live_server.url}{declaration.route}/1?view=form")
        page.locator("main article[data-record-sheet]").wait_for()
        page.wait_for_load_state("networkidle")
        button = page.get_by_role("button", name="Edit", exact=True)
        if button.count() == 1 and button.is_enabled():
            edit(page)
            faults += [f"{declaration.model} editing: {x}" for x in labels_without_value(page)]
            page.get_by_role("button", name="Discard changes").click()
        page.unroute(url)
    assert walked > 15, walked
    assert not faults, "\n".join(dict.fromkeys(faults))


def test_the_code_tab_without_a_repository_is_one_line(signed_in, live_server, ui_world):
    page = signed_in
    go(page, live_server, f"/environments/{ui_world['prod'].pk}?view=form#tab=code")
    panel = page.locator("main article [role=tabpanel]")
    expect(panel.get_by_text("No main repository yet.")).to_be_visible()
    expect(panel.get_by_role("button", name="Add repository")).to_be_visible()
    expect(panel.locator("dt")).to_have_count(0)


@pytest.mark.parametrize("width", (1440, 375))
def test_a_name_that_holds_its_kind_keeps_the_head_where_it_was(signed_in, live_server, width):
    page = signed_in
    go(page, live_server, "/clients/new", width)
    before = top(page, "main article dl dt")
    page.get_by_role("textbox", name="Name", exact=True).fill("Phone Client")
    page.get_by_role("textbox", name="Short name").fill("phone-client")
    page.get_by_role("button", name="Save changes").click()
    saved = page.get_by_role("heading", name="Phone Client", level=1)
    expect(saved).to_be_visible(timeout=30000)
    settled(page)
    expect(page.locator("main article [data-record-kind]")).to_have_text("Client")
    assert abs(top(page, "main article dl dt") - before) < 0.5


def long_records() -> list[str]:
    client = Client.objects.create(name=LONG, slug="long-client")
    project = Project.objects.create(
        name="ERP and point of sale for all forty-two shops, warehouse and accounting",
        client=client,
    )
    environment = Environment.objects.create(
        project=project, client=client, name=f"{project.name} / Production", kind="production"
    )
    return [
        f"/clients/{client.pk}",
        f"/projects/{project.pk}?view=form",
        f"/environments/{environment.pk}?view=form",
    ]


# boxes whose words do not fit, and the title field or its star past the card
CUT_JS = r"""() => {
  const card = document.querySelector('main article [data-title-stack]').closest('section').parentElement;
  // a picker's box is one line: while it is not typed in, its whole name is drawn over it
  const covered = e => e.closest('[data-words]') && getComputedStyle(e).color === 'rgba(0, 0, 0, 0)';
  const out = [...card.querySelectorAll('textarea, input:not([type=checkbox])')]
    .filter(e => e.offsetWidth > 20 && !covered(e) && (e.scrollWidth > e.clientWidth + 1 || e.scrollHeight > e.clientHeight + 1))
    .map(e => e.value);
  for (const picker of card.querySelectorAll('[data-words]'))
    if (picker.scrollWidth > picker.clientWidth + 1) out.push(picker.dataset.words);
  const mark = card.querySelector('[data-title-stack] [data-required] > div');
  if (mark) {
    const star = getComputedStyle(mark, '::after');
    const right = mark.getBoundingClientRect().left + parseFloat(star.left) + parseFloat(star.width);
    if (right > card.getBoundingClientRect().right) out.push('the star');
  }
  return out;
}"""


@pytest.mark.parametrize("width", (1440, 375))
def test_long_names_wrap_in_edit_as_they_are_read(signed_in, live_server, width):
    page = signed_in
    for route in long_records():
        go(page, live_server, route, width)
        page.evaluate("() => document.fonts.ready")
        reading = places(page)
        edit(page)
        page.wait_for_load_state("networkidle")
        assert page.evaluate(CUT_JS) == [], route
        editing = places(page)
        assert [p[0] for p in editing] == [p[0] for p in reading], route
        assert [
            (a, b) for a, b in zip(reading, editing, strict=True)
            if abs(a[1] - b[1]) >= 0.5 or abs(a[2] - b[2]) >= 0.5
        ] == [], route  # fmt: skip
        page.get_by_role("button", name="Discard changes").click()


def test_a_long_title_takes_no_new_line(signed_in, live_server):
    page = signed_in
    go(page, live_server, long_records()[1], 375)
    edit(page)
    name = page.get_by_role("textbox", name="Name", exact=True)
    value = name.input_value()
    name.press("Control+End")
    page.keyboard.insert_text("\nand more")
    expect(name).to_have_value(f"{value} and more")
    name.press("Enter")  # saves, as in any field of one line
    saved = page.get_by_role("heading", name=f"{value} and more", level=1)
    expect(saved).to_be_visible(timeout=30000)


def test_escape_loses_nothing_that_was_typed(signed_in, live_server):
    page = signed_in
    go(page, live_server, "/clients/new")
    name = page.get_by_role("textbox", name="Name", exact=True)
    name.fill("Typed client")
    page.get_by_role("button", name="Add person").click()
    person = page.get_by_role("textbox", name="Row 1 Name")
    person.fill("Ada")
    person.press("Escape")  # leaves the line
    expect(person).not_to_be_focused()
    page.keyboard.press("Escape")  # and ends nothing while something is typed
    name.press("Escape")
    expect(name).to_have_value("Typed client")
    expect(person).to_have_value("Ada")
    assert page.url.endswith("/clients/new")


def test_escape_ends_an_edit_that_changed_nothing(signed_in, live_server, ui_world):
    page = signed_in
    go(page, live_server, f"/clients/{ui_world['prod'].client_id}")
    edit(page)
    # the mouse still rests where Edit was pressed, in a hand that is never quite still: no hint
    # of Save opens and takes the key
    save = page.get_by_role("button", name="Save changes").bounding_box()
    assert save
    page.mouse.move(save["x"] + save["width"] / 2 + 2, save["y"] + save["height"] / 2 + 1)
    page.wait_for_timeout(800)
    expect(page.get_by_role("tooltip")).to_have_count(0)
    page.get_by_role("textbox", name="Short name").press("Escape")
    expect(page.get_by_role("button", name="Edit", exact=True)).to_be_visible()


def test_on_new_one_tab_leads_from_the_name_to_the_next_field(signed_in, live_server):
    page = signed_in
    go(page, live_server, "/clients/new")
    page.get_by_role("textbox", name="Name", exact=True).focus()
    page.keyboard.press("Tab")
    short = page.get_by_role("textbox", name="Short name")
    expect(short).to_be_focused()
    # the help is read with the field that has it, now that the Tab key passes its sign
    assert short.evaluate(
        "e => e.getAttribute('aria-describedby').split(' ')"
        ".map(id => document.getElementById(id).textContent).join(' ')"
    ).strip()


# the boxes of the star, the red mark and the help of the title, and where the typed words end
TITLE_JS = r"""() => {
  const stack = document.querySelector('main article [data-title-stack]');
  const control = stack.querySelector('[data-required] > div');
  const field = control.querySelector('input, textarea');
  const base = control.getBoundingClientRect(), after = getComputedStyle(control, '::after');
  const box = (l, r) => [l, r];
  const ruler = document.createElement('canvas').getContext('2d');
  // the placeholder is drawn in the normal weight and spacing (Views.module.css)
  const own = getComputedStyle(field), weight = field.value ? own.fontWeight : '400';
  ruler.font = `${weight} ${own.fontSize} ${own.fontFamily}`;
  ruler.letterSpacing = field.value ? own.letterSpacing : '0px';
  const star = base.left + parseFloat(after.left);
  const at = e => e && box(e.getBoundingClientRect().left, e.getBoundingClientRect().right);
  return {
    words: field.getBoundingClientRect().left + ruler.measureText(field.value || field.placeholder).width,
    star: box(star, star + parseFloat(after.width)),
    mark: at(control.querySelector('span svg')),
    help: at(stack.querySelector('[aria-label^=Help] svg')),
  };
}"""


def apart(one: list[float] | None, other: list[float] | None) -> bool:
    return not one or not other or one[1] <= other[0] + 0.5 or other[1] <= one[0] + 0.5


@pytest.mark.parametrize("width", (1440, 375))
def test_the_star_follows_the_words_and_lies_on_nothing(signed_in, live_server, width):
    page = signed_in
    for route, typed in (
        ("/secrets/new", ""),
        ("/environments/new", "Trial"),
        ("/clients/new", "A"),
    ):
        go(page, live_server, route, width)
        if typed:
            page.get_by_role("textbox", name="Name", exact=True).fill(typed)
        seen = page.evaluate(TITLE_JS)
        # as beside a label: the words, their help if they have one, then the star
        before = seen["help"][1] if seen["help"] else seen["words"]
        assert 0 <= seen["star"][0] - before <= 8, (route, seen)
        assert not seen["help"] or 0 <= seen["help"][0] - seen["words"] <= 14, (route, seen)
    go(page, live_server, "/secrets/new", width)
    page.get_by_role("button", name="Save changes").click()
    page.locator("main article [data-state=error]").first.wait_for()
    seen = page.evaluate(TITLE_JS)
    assert seen["mark"] and seen["help"], seen
    assert apart(seen["star"], seen["mark"]), seen
    assert apart(seen["star"], seen["help"]), seen
    assert apart(seen["mark"], seen["help"]), seen


def test_the_lines_of_a_table_stand_where_they_stood_on_edit(signed_in, live_server, ui_world):
    page = signed_in
    client = ui_world["prod"].client
    ClientContact.objects.create(client=client, name="Layla Haddad", email="layla@acme.example.com")
    ClientContact.objects.create(client=client, name="Omar Said", email="omar@acme.example.com")
    go(page, live_server, f"/clients/{client.pk}")
    rows = "els => els.slice(0, 2).map(e => e.getBoundingClientRect().top)"
    body = page.locator("main article table tbody tr")
    before = body.evaluate_all(rows)
    edit(page)
    page.get_by_role("textbox", name="Row 1 Name").wait_for()
    assert body.evaluate_all(rows) == before
    expect(body.last).to_contain_text("Add person")


# the contrast of a button's letters with what stands behind them, its opacity included
CONTRAST_JS = r"""e => {
  const parse = c => { const n = c.match(/[\d.]+/g).map(Number); return { rgb: n.slice(0, 3), a: n[3] ?? 1 }; };
  const mix = (over, under, a) => over.map((v, i) => v * a + under[i] * (1 - a));
  const behind = n => { for (; n; n = n.parentElement) { const c = parse(getComputedStyle(n).backgroundColor); if (c.a === 1) return c.rgb; } return [255, 255, 255]; };
  const style = getComputedStyle(e), opacity = Number(style.opacity), page = behind(e.parentElement);
  const own = parse(style.backgroundColor);
  const ground = mix(mix(own.rgb, page, own.a), page, opacity);
  const letters = mix(parse(style.color).rgb, page, opacity);
  const light = rgb => rgb.map(v => v / 255).map(v => v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4)
    .reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
  const [a, b] = [light(letters), light(ground)].sort((x, y) => y - x);
  return (a + 0.05) / (b + 0.05);
}"""


@pytest.mark.parametrize("theme", ("light", "dark"))
def test_save_that_cannot_be_used_is_readable(signed_in, live_server, ui_world, theme):
    page = signed_in
    go(page, live_server, f"/clients/{ui_world['prod'].client_id}")
    page.evaluate(f"document.documentElement.dataset.theme = '{theme}'")
    edit(page)
    save = page.get_by_role("button", name="Save changes")
    expect(save).to_have_attribute("aria-disabled", "true")
    page.mouse.move(0, 0)
    page.wait_for_timeout(500)
    assert save.evaluate(CONTRAST_JS) >= 3


def test_the_globe_keeps_its_colour_while_editing(signed_in, live_server, ui_world):
    page = signed_in
    go(page, live_server, f"/environments/{ui_world['prod'].pk}?view=form")
    colour = "e => getComputedStyle(e).color"
    badge = "main article dd [data-kind=production] svg"
    read = page.locator(badge).evaluate(colour)
    edit(page)
    assert page.locator(badge).evaluate(colour) == read


# the first and last row and the first column of the letters in a picture of the title; a line
# from side to side is a border, not a letter
INK_JS = r"""async png => {
  const bytes = Uint8Array.from(atob(png), c => c.charCodeAt(0));
  const image = await createImageBitmap(new Blob([bytes], {type: 'image/png'}));
  const g = new OffscreenCanvas(image.width, image.height).getContext('2d');
  g.drawImage(image, 0, 0);
  const d = g.getImageData(0, 0, image.width, image.height).data;
  const grey = (x, y) => { const i = 4 * (y * image.width + x); return d[i] + d[i + 1] + d[i + 2]; };
  const ground = grey(0, 0);
  let far = 0;
  for (let y = 0; y < image.height; y++)
    for (let x = 0; x < image.width; x++) far = Math.max(far, Math.abs(ground - grey(x, y)));
  const rows = [], columns = [];
  for (let y = 0; y < image.height; y++) {
    const ink = [...Array(image.width).keys()].filter(x => Math.abs(ground - grey(x, y)) > far / 2);
    if (ink.length && ink.length < image.width * 0.8) { rows.push(y); columns.push(ink[0]); }
  }
  return [rows[0], rows.at(-1), Math.min(...columns)];
}"""

# where the words of the title stand while read, with room around them
TITLE_CLIP_JS = r"""() => {
  scrollTo(0, 0);
  const title = document.querySelector('main [data-title-stack] :is(h1, h2)');
  const range = document.createRange();
  range.selectNodeContents(document.createTreeWalker(title, NodeFilter.SHOW_TEXT).nextNode());
  const words = range.getBoundingClientRect();
  return {x: Math.floor(words.left) - 3, y: Math.floor(words.top) - 4,
          width: Math.min(Math.floor(words.width) + 3, 60), height: Math.ceil(words.height) + 8};
}"""


def ink(page: Page, clip: dict[str, int]) -> list[int]:
    page.evaluate("() => { document.activeElement?.blur(); scrollTo(0, 0) }")
    page.mouse.move(0, 0)
    picture = page.screenshot(clip=clip, animations="disabled")  # type: ignore[arg-type]
    return list(page.evaluate(INK_JS, base64.b64encode(picture).decode()))


def title_on_edit(page: Page, address: str, width: int) -> tuple[list[int], list[int]] | None:
    """The letters of the title while read and in Edit; nothing where Edit is not offered."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(address)
    page.locator("main article[data-record-sheet]").wait_for()
    page.wait_for_load_state("networkidle")
    page.evaluate("() => document.fonts.ready")
    button = page.get_by_role("button", name="Edit", exact=True)
    if button.count() != 1 or not button.is_enabled():
        return None
    windows = page.get_by_role("dialog")
    while windows.count():  # a side request for a record that does not exist may say so
        windows.last.get_by_role("button", name="Close").first.click()
        page.wait_for_timeout(300)
    clip = page.evaluate(TITLE_CLIP_JS)
    read = ink(page, clip)
    edit(page)
    seen = read, ink(page, clip)
    page.get_by_role("button", name="Discard changes").click()
    return seen


@pytest.mark.parametrize("width", (1440, 375))
def test_the_title_does_not_move_on_edit_in_any_form(signed_in, live_server, ui_world, width):
    page = signed_in
    faults, walked = [], 0
    for declaration in declarations().values():
        if declaration.model in ("discovery.Resource", "discovery.Candidate"):
            continue
        found = page.request.get(live_server.url + declaration.endpoint).json()
        results = found.get("results") if isinstance(found, dict) else found
        keys = [results[0]["id"]] if results else []
        if declaration.model == "tenancy.Environment":
            keys = [ui_world["prod"].pk, ui_world["envs"][0].pk]
        mock = None
        if not keys:
            if (bare := minimal(page, live_server, declaration)) is None:
                continue
            keys, mock = (
                [1],
                re.compile(
                    re.escape(f"{live_server.url}{declaration.endpoint.rstrip('/')}/1")
                    + r"/?(\?.*)?$"
                ),
            )
            page.route(mock, partial(answer, json.dumps(bare[0])))
        for key in keys:
            address = f"{live_server.url}{declaration.route}/{key}?view=form"
            if (seen := title_on_edit(page, address, width)) is None:
                continue
            walked += 1
            if seen[0] != seen[1]:
                faults.append(f"{declaration.model} {key}: read {seen[0]}, Edit {seen[1]}")
        if mock:
            page.unroute(mock)
    assert walked > 10, walked
    assert not faults, f"top, bottom and left of the letters at {width}\n" + "\n".join(faults)


def test_a_date_and_time_row_is_as_high_in_edit_as_read(signed_in, live_server, ui_world):
    window = MaintenanceWindow.objects.create(
        environment=ui_world["envs"][0],
        reason="Upgrade",
        starts_at=timezone.now(),
        ends_at=timezone.now() + timedelta(hours=1),
    )
    route = declarations()["monitoring.MaintenanceWindow"].route
    go(page := signed_in, live_server, f"{route}/{window.pk}?view=form")
    cells = page.locator("main article dd")
    heights = "cells => cells.map(cell => cell.getBoundingClientRect().height)"
    reading = cells.evaluate_all(heights)
    edit(page)
    assert cells.evaluate_all(heights) == reading
