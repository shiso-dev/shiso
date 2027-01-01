"""The last round of the small details: a word said once, sections that stand apart, a header
that holds still while the count arrives, and a secondary button that is darker when held."""

import base64
from typing import Any

import pytest
from playwright.sync_api import FloatRect, Page, expect

from base.tests.outbox_helpers import committed
from fleet.operations.models import Operation

from .test_frame_and_trail_e2e import box, go, start
from .test_screen_details_e2e import RIGHT_END, answering
from .test_u4a_e2e import ui_world as ui_world
from .test_web_e2e import page as page  # noqa: PLC0414

pytestmark = [pytest.mark.e2e, committed]


def technical_details(page: Page, live_server: Any, operation: Operation) -> None:
    go(page, live_server, f"/operations/{operation.pk}?view=form")
    page.get_by_role("tab", name="Technical details").click()
    expect(page.get_by_text("Digest")).to_be_visible()


def test_a_label_that_is_the_kind_is_not_said_again_in_its_value(page, live_server, ui_world):
    start(page, live_server, ui_world)
    operation = ui_world["operations"][0]
    server = {"type": "host", "id": 2}
    Operation.objects.filter(pk=operation.pk).update(
        result={"host": 1, "server": server, "targets": [{"type": "host", "id": 3}]}
    )
    technical_details(page, live_server, operation)
    rows = page.locator("section[aria-label=Result] dl > div")
    expect(rows).to_have_count(3)
    said = [(row.locator("dt").inner_text(), row.locator("dd").inner_text()) for row in rows.all()]
    assert said == [("Server", "ID 1"), ("Server", "ID 2"), ("Targets", "Server, ID 3")]


# The blank space a person sees: from the last line of letters to the next.
SPACES = """() => {
  const lines = e => { const range = document.createRange(); range.selectNodeContents(e);
    return [...range.getClientRects()].filter(r => r.width); };
  const top = all => Math.min(...all.flatMap(e => lines(e).map(r => r.top)));
  const bottom = all => Math.max(...all.flatMap(e => lines(e).map(r => r.bottom)));
  const sections = [...document.querySelectorAll('[role=tabpanel] section[aria-label]')];
  const headings = sections.slice(1).map((s, i) =>
    top([s.querySelector('h2')]) - bottom([...sections[i].querySelectorAll('dt, dd')]));
  const leaf = row => row && !row.querySelector('dl');
  const rows = sections.flatMap(s => [...s.querySelectorAll('dl > div')]
    .filter(row => leaf(row) && leaf(row.nextElementSibling))
    .map(row => top([...row.nextElementSibling.children]) - bottom([...row.children])));
  return {headings, rows};
}"""


@pytest.mark.parametrize("width", [375, 1440])
def test_a_section_stands_further_off_than_a_row(page, live_server, ui_world, width):
    start(page, live_server, ui_world)
    operation = ui_world["operations"][0]
    Operation.objects.filter(pk=operation.pk).update(result={"done": True, "exit_code": 0})
    page.set_viewport_size({"width": width, "height": 900})
    technical_details(page, live_server, operation)
    spaces: dict[str, list[float]] = page.evaluate(SPACES)
    assert len(spaces["headings"]) == 2 and spaces["rows"], spaces
    row = max(spaces["rows"])
    assert all(1.7 * row <= space <= 2.6 * row for space in spaces["headings"]), spaces


# Keeps the answer about the count back until the test says which number it is.
HELD = """(() => {
  const arrived = new Promise(resolve => { window.arrive = resolve; });
  const real = window.fetch;
  window.fetch = async (input, init) => {
    if (!String(input.url ?? input).endsWith('/api/v1/attention?page_size=1&mine=true'))
      return real(input, init);
    const count = await arrived, found = await (await real(input, init)).json();
    return new Response(JSON.stringify({...found, count}),
      {headers: {'Content-Type': 'application/json'}});
  };
})()"""


@pytest.mark.parametrize("count", [0, 80, 295])
def test_the_header_holds_still_while_the_count_arrives(page, live_server, ui_world, count):
    start(page, live_server, ui_world)
    page.add_init_script(HELD)
    for width, controls in ((1440, 5), (375, 3)):  # a phone: bell, Attention, account
        page.set_viewport_size({"width": width, "height": 900})
        # not go(): the page stays busy while a request is open, this one included
        page.goto(live_server.url + "/projects?view=list")
        expect(page.locator("main h1")).to_be_visible()
        page.evaluate("document.fonts.ready.then(() => true)")
        header = page.locator("header")
        expect(header.get_by_role("link", name="Attention", exact=True)).to_be_visible()
        before = [end["x"] for end in page.evaluate(RIGHT_END)]
        assert len(before) == controls, before
        page.evaluate("count => window.arrive(count)", count)
        expect(header.get_by_role("link", name=f"Attention, {count}")).to_be_visible(timeout=30000)
        assert [end["x"] for end in page.evaluate(RIGHT_END)] == before, width


LIGHT = """async data => {
  const image = new Image(); image.src = 'data:image/png;base64,' + data; await image.decode();
  const canvas = document.createElement('canvas');
  [canvas.width, canvas.height] = [image.width, image.height];
  const pen = canvas.getContext('2d'); pen.drawImage(image, 0, 0);
  const [r, g, b] = pen.getImageData(0, 0, 1, 1).data;
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}"""


def body_light(page: Page, reader: Page, button: Any) -> float:
    """How light the button's body is where it has no letters, as the screen shows it."""
    page.wait_for_timeout(300)  # the hover's own transition
    found = box(button)
    at: FloatRect = {
        "x": found["x"] + 5,
        "y": found["y"] + found["height"] / 2,
        "width": 1,
        "height": 1,
    }
    light: float = reader.evaluate(LIGHT, base64.b64encode(page.screenshot(clip=at)).decode())
    return light


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_held_secondary_button_is_darker(page, live_server, ui_world, scheme):
    start(page, live_server, ui_world)
    page.emulate_media(color_scheme=scheme)
    assert page.context.browser
    reader = page.context.browser.new_page()  # empty: the app's content policy does not reach it
    go(page, live_server, f"/projects/{ui_world['prod'].project_id}?view=form")
    button = page.get_by_role("button", name="New", exact=True)
    assert button.get_attribute("data-kind") is None  # the secondary kind
    button.hover()
    over = body_light(page, reader, button)
    page.mouse.down()
    down = body_light(page, reader, button)
    page.mouse.move(0, 600)  # let go elsewhere, so nothing happens
    page.mouse.up()
    reader.close()
    assert down <= over * 0.9, (over, down)


STANDS_OUT = """([part, ground]) => {
  // the browser itself turns any colour into the red, green and blue the screen shows
  const pen = document.createElement('canvas').getContext('2d', {willReadFrequently: true});
  const painted = (...colours) => {
    for (const c of colours) { pen.fillStyle = c; pen.fillRect(0, 0, 1, 1); }
    return [...pen.getImageData(0, 0, 1, 1).data].slice(0, 3).map(v => v / 255).map(
      v => v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
  };
  const light = ([r, g, b]) => 0.2126 * r + 0.7152 * g + 0.0722 * b + 0.05;
  const [a, b] = [light(painted(ground, ...part)), light(painted(ground))];
  return Math.max(a, b) / Math.min(a, b);
}"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_quiet_count_and_the_end_of_a_chip_are_seen(page, live_server, ui_world, scheme):
    start(page, live_server, ui_world)
    page.emulate_media(color_scheme=scheme)
    answering(page, 0)
    go(page, live_server, "/environments?view=list&filter=not_checked")

    def ground(locator: Any) -> str:
        found: str = locator.evaluate("e => getComputedStyle(e).backgroundColor")
        return found

    pill = page.locator("header").get_by_role("link", name="Attention, 0").locator("span").last
    header = ground(page.locator("header"))
    assert page.evaluate(STANDS_OUT, [[ground(pill)], header]) >= 1.1, (ground(pill), header)
    chip = page.locator("[class*=searchBox] [class*=filterChip]").first
    field = ground(page.locator("[class*=searchBox]").first)
    at_rest = page.evaluate(STANDS_OUT, [[ground(chip)], field])
    cross = chip.get_by_role("button")
    cross.hover()
    page.wait_for_timeout(300)
    pointed = page.evaluate(STANDS_OUT, [[ground(chip), ground(cross)], field])
    assert pointed > at_rest, (ground(chip), ground(cross), field)
