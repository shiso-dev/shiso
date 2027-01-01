"""Small things a person sees: buttons in fields, tabs, technical details, the header's right
end, pages with a list at the side, labels and titles."""

import re
from typing import Any

import pytest
from playwright.sync_api import Locator, Page, expect

from base.audit.models import AuditEvent
from base.tests.outbox_helpers import committed
from base.vault import services as vault
from base.vault.models import Secret
from fleet.operations.models import Operation, PlanRevision

from .test_frame_and_trail_e2e import box, go, start
from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_web_e2e import page as page  # noqa: PLC0414

pytestmark = [pytest.mark.e2e, committed]


def style(locator: Locator, *names: str, pseudo: str = "") -> list[str]:
    found: list[str] = locator.evaluate(
        "(e, [names, pseudo]) => names.map(n => getComputedStyle(e, pseudo || null)[n])",
        [list(names), pseudo],
    )
    return found


def hovered(page: Page, locator: Locator) -> list[str]:
    locator.hover()
    page.wait_for_timeout(300)  # the hover's own transition
    return style(locator, "boxShadow", "transform")


def test_a_button_in_a_field_stays_in_it_and_no_button_lifts(page, live_server, ui_world):
    start(page, live_server, ui_world)
    go(page, live_server, "/projects?view=list")
    arrow = page.get_by_role("button", name="Search options")
    assert hovered(page, arrow) == ["none", "none"]
    field = arrow.locator("xpath=..")
    outer, inner = box(field), box(arrow)
    assert outer["y"] - 0.5 <= inner["y"]
    assert inner["y"] + inner["height"] <= outer["y"] + outer["height"] + 0.5
    new = page.locator("#record-create button, [data-page-frame] button[data-kind=primary]")
    assert hovered(page, new.first)[1] == "none"
    page.context.clear_cookies()
    page.goto(live_server.url + "/accounts/login/")
    assert hovered(page, page.get_by_role("button", name="Sign in"))[1] == "none"


def test_a_tab_has_a_soft_ring_for_the_keyboard_and_none_for_the_mouse(page, live_server, ui_world):
    start(page, live_server, ui_world)
    go(page, live_server, f"/operations/{ui_world['operations'][0].pk}?view=form")
    tab = page.get_by_role("tab", name="Technical details")
    tab.click()
    expect(page.get_by_text("Digest")).to_be_visible()
    assert style(tab, "outlineStyle") == ["none"]
    assert style(tab, "boxShadow", pseudo="::before") == ["none"]
    page.keyboard.press("ArrowLeft")
    page.keyboard.press("ArrowRight")
    assert style(tab, "outlineStyle") == ["none"]
    ring, radius, bottom = style(
        tab, "boxShadow", "borderTopLeftRadius", "bottom", pseudo="::before"
    )
    assert ring != "none" and radius != "0px"
    assert float(bottom.removesuffix("px")) >= 2  # clear of the line under the chosen tab
    for name in ("Plan", "Technical details"):  # the mouse, after the keyboard
        other = page.get_by_role("tab", name=name)
        other.click()
        assert style(other, "outlineStyle") == ["none"]
        assert style(other, "boxShadow", pseudo="::before") == ["none"]


SECTIONS = """() => [...document.querySelectorAll('[role=tabpanel] section[aria-label]')].map(s => {
  const x = e => e.getBoundingClientRect().left - s.getBoundingClientRect().left;
  const base = e => { const mark = document.createElement('span');
    mark.style.cssText = 'display:inline-block;inline-size:0;block-size:0;vertical-align:baseline';
    e.prepend(mark); const y = mark.getBoundingClientRect().top; mark.remove(); return y; };
  const heading = s.querySelector('h2');
  const rows = [...s.querySelectorAll('dt')].map(t => {
    const d = t.nextElementSibling;
    const value = d && d.tagName === 'DD' && !d.querySelector('dl') ? d : null;
    return {label: t.textContent, indent: x(t) + parseFloat(getComputedStyle(t).paddingLeft),
      value: value && value.getBoundingClientRect().left,
      drift: value && Math.abs(base(t) - base(value)),
      below: value && value.getBoundingClientRect().top >= t.getBoundingClientRect().bottom - 1,
      under: value && x(value) + parseFloat(getComputedStyle(value).paddingLeft)};
  });
  return {name: s.getAttribute('aria-label'), heading: heading && heading.textContent,
    over: heading && rows.length && heading.getBoundingClientRect().bottom
      <= s.querySelector('dt').getBoundingClientRect().top + 1,
    bullets: [...s.querySelectorAll('li')]
      .filter(l => getComputedStyle(l).listStyleType !== 'none').length,
    text: s.textContent, rows};
})"""


def test_technical_details_line_up(page, live_server, ui_world):
    start(page, live_server, ui_world)
    operation = ui_world["operations"][0]
    # a result, a list of two, and an object of which the plan view shows nothing
    Operation.objects.filter(pk=operation.pk).update(
        result={"checks": [{"name": "disk"}, {"name": "memory"}], "exit_code": 0}
    )
    revision = PlanRevision.objects.filter(operation=operation).get()
    content = {**revision.content, "where": {"host_id": 3}}
    PlanRevision.objects.filter(pk=revision.pk).update(content=content)
    go(page, live_server, f"/operations/{ui_world['operations'][0].pk}?view=form")
    page.get_by_role("tab", name="Technical details").click()
    expect(page.get_by_text("Digest")).to_be_visible()
    sections: list[dict[str, Any]] = page.evaluate(SECTIONS)
    named = {s["name"]: s for s in sections}
    assert {"Plan identifiers", "Latest plan", "Result"} <= set(named)
    assert [r["value"] is None for r in named["Result"]["rows"]].count(True) == 1  # "Checks"
    assert "Where" not in named["Latest plan"]["text"]  # nothing of it is shown
    for section in sections:
        assert section["heading"].startswith(section["name"]), section
        assert section["over"] and not section["bullets"], section
        values = {round(r["value"]) for r in section["rows"] if r["value"] is not None}
        assert len(values) <= 1, (section["name"], section["rows"])
        for row in section["rows"]:
            assert round(row["indent"]) % 16 == 0, row
            assert row["value"] is None or row["drift"] <= 1, row
    assert f"Environment, ID {ui_world['envs'][0].pk}" in named["Plan identifiers"]["text"]
    plan = named["Latest plan"]["text"]
    assert "Created at" not in plan and "ago (" in plan.replace("Just now (", "ago (")
    page.set_viewport_size({"width": 375, "height": 900})
    phone = page.evaluate(SECTIONS)
    for row in [r for s in phone for r in s["rows"] if r["value"] is not None]:
        assert row["below"] and abs(row["under"] - row["indent"]) <= 1, row


# Only what a person sees counts: an element kept hidden for its place is no part of the picture.
RIGHT_END = """() => {
  const seen = e => [...e.querySelectorAll('svg, span, kbd')].filter(c => {
    const r = c.getBoundingClientRect(), s = getComputedStyle(c);
    return r.width && s.visibility === 'visible' && !c.closest('[class*=srOnly]');
  }).map(c => c.getBoundingClientRect());
  return [...document.querySelector('header').querySelectorAll('a, button')].filter(e =>
    e.getBoundingClientRect().width && /^(Inbox|Attention|Search$|Theme|Account)/.test(
      e.getAttribute('aria-label') || e.textContent.trim())).map(e => {
    const r = e.getBoundingClientRect(), boxes = seen(e);
    return {x: r.left, end: r.right, height: r.height,
      from: Math.min(...boxes.map(c => c.left)), to: Math.max(...boxes.map(c => c.right))};
  }).sort((a, b) => a.x - b.x);
}"""

# Where the page's own content ends: the line the cards end on.
LINE = """() => { const e = document.querySelector('#main');
  return e.getBoundingClientRect().right - parseFloat(getComputedStyle(e).paddingRight); }"""


def answering(page: Page, count: int) -> None:
    """The app's own request answers with `count` things waiting."""

    def answer(route: Any) -> None:
        found = route.fetch()
        route.fulfill(response=found, json={**found.json(), "count": count})

    page.route("**/api/v1/attention?page_size=1&mine=true", answer)


@pytest.mark.parametrize("width", [375, 1280, 1440, 1800])
@pytest.mark.parametrize("count", [0, 7, 80, 295])
def test_the_right_end_of_the_header_is_even(page, live_server, ui_world, width, count):
    start(page, live_server, ui_world)
    page.set_viewport_size({"width": width, "height": 900})
    answering(page, count)
    go(page, live_server, "/projects?view=list")
    attention = page.locator("header").get_by_role("link", name=f"Attention, {count}")
    expect(attention).to_have_attribute("title", "Urgent, or waiting for your approval")
    pill = attention.locator("span").last
    expect(pill).to_have_text("99+" if count > 99 else str(count))
    expect(pill).to_be_visible()
    assert pill.evaluate("e => e.scrollWidth <= e.clientWidth")
    assert box(pill)["width"] == pytest.approx(30, abs=1)  # two digits, whatever the number
    ends = page.evaluate(RIGHT_END)
    assert len({e["height"] for e in ends}) == 1, ends
    seen = [b["from"] - a["to"] for a, b in zip(ends, ends[1:], strict=False)]
    assert max(seen) - min(seen) <= 4, seen
    # at rest the avatar ends where the cards end
    avatar = box(page.get_by_role("button", name="Account menu").locator("span").last)
    assert avatar["x"] + avatar["width"] == pytest.approx(page.evaluate(LINE), abs=1)
    account = page.get_by_role("button", name="Account menu")
    assert style(account, "backgroundColor") == ["rgba(0, 0, 0, 0)"]
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    inside = box(attention)
    icon, count_box = box(attention.locator("svg")), box(pill)
    assert icon["x"] - inside["x"] >= 4
    assert inside["x"] + inside["width"] - count_box["x"] - count_box["width"] >= 4


def test_the_search_shortcut_is_one_key(page, live_server, ui_world):
    start(page, live_server, ui_world)
    go(page, live_server, "/projects?view=list")
    caps = page.get_by_role("button", name="Search", exact=True).locator("kbd")
    assert all(style(caps.nth(i), "borderTopWidth") == ["0px"] for i in range(caps.count()))
    assert style(caps.first.locator("xpath=.."), "borderTopWidth") == ["1px"]


def test_a_header_button_keeps_its_tint_while_its_menu_is_open(page, live_server, ui_world):
    start(page, live_server, ui_world)
    go(page, live_server, "/projects?view=list")
    header = page.locator("header")
    radii = set()
    for name in ("Account menu", "Theme", "Inbox", "Search"):
        button = header.get_by_role("button", name=re.compile(f"^{name}"))
        button.click()
        page.mouse.move(640, 700)
        page.wait_for_timeout(300)
        assert style(button, "backgroundColor") != ["rgba(0, 0, 0, 0)"], name
        radii.add(style(button, "borderTopLeftRadius")[0])
        page.keyboard.press("Escape")
    radii.add(style(header.get_by_role("link", name="Attention"), "borderTopLeftRadius")[0])
    assert len(radii) == 1, radii


@pytest.mark.parametrize("width", [1534, 1800, 2200])
def test_a_page_with_a_side_list_ends_where_its_header_does(page, live_server, ui_world, width):
    start(page, live_server, ui_world)
    page.set_viewport_size({"width": width, "height": 900})
    env = ui_world["envs"][0]
    go(page, live_server, f"/projects/{env.project_id}?view=workspace&child={env.pk}")
    content = page.locator("[data-workspace-content]")
    header = content.locator("[data-page-frame]")
    expect(content.locator("[data-record-sheet]")).to_be_visible()
    ends = page.evaluate("""() => {
      const right = e => { const r = e.getBoundingClientRect();
        return r.right - parseFloat(getComputedStyle(e).paddingRight); };
      const top = document.querySelector('[data-workspace-content]');
      const parts = '[data-record-sheet], [data-record-sheet] ~ *, [class*=controlPanel]';
      return [right(top), ...[...top.querySelectorAll(parts)]
        .filter(e => e.getBoundingClientRect().width).map(right)];
    }""")
    assert header.count() == 1 and max(ends) - min(ends) <= 1, ends


def test_the_narrowest_header_holds_three_digits_in_one_row(page, live_server, ui_world):
    start(page, live_server, ui_world)
    page.set_viewport_size({"width": 320, "height": 900})
    answering(page, 295)
    go(page, live_server, "/projects?view=list")
    header = page.locator("header")
    attention = header.get_by_role("link", name="Attention, 295")
    expect(attention).to_be_visible()
    account = box(header.get_by_role("button", name="Account menu"))
    assert account["y"] < box(attention)["y"] + box(attention)["height"]  # one row
    logo = box(header.get_by_role("link", name="SHISO: All apps").locator("img:visible"))
    name = box(header.get_by_role("button", name=re.compile(r": switch app$")))
    assert name["x"] - logo["x"] - logo["width"] >= 8
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_a_button_in_the_search_field_has_room_round_its_tint(page, live_server, ui_world):
    start(page, live_server, ui_world)
    go(page, live_server, "/environments?view=list&filter=not_checked")  # a chip
    words = page.locator("[class*=searchBox] input")
    expect(page.locator("[class*=searchBox] [class*=filterChip] button")).to_have_count(1)
    arrow = page.get_by_role("button", name="Search options")
    for width, path in ((1280, None), (375, "/environments?view=list")):
        page.set_viewport_size({"width": width, "height": 900})
        if path:  # a chip would take the arrow to a second line
            go(page, live_server, path)
        arrow.hover()
        tile: dict[str, float] = arrow.evaluate("""e => {
          const field = e.closest('[class*=searchBox]').getBoundingClientRect();
          const s = getComputedStyle(e, '::before'), r = e.getBoundingClientRect();
          const inset = s.content === 'none' ? [0, 0, 0] :
            [parseFloat(s.top), parseFloat(s.right), parseFloat(s.bottom)];
          return {top: r.top + inset[0] - field.top, end: field.right - r.right + inset[1],
            bottom: field.bottom - r.bottom + inset[2]};
        }""")
        assert tile["top"] >= 3, tile
        assert abs(tile["top"] - tile["bottom"]) <= 1 and abs(tile["top"] - tile["end"]) <= 1, tile
    page.set_viewport_size({"width": 1280, "height": 900})
    go(page, live_server, "/environments?view=list&filter=not_checked")
    cross = page.locator("[class*=searchBox] [class*=filterChip] button").first
    page.mouse.move(640, 700)
    rest = style(cross, "backgroundColor")
    cross.hover()
    page.wait_for_timeout(300)
    assert style(cross, "backgroundColor") != rest
    words.focus()
    page.keyboard.press("Shift+Tab")
    expect(cross).to_be_focused()
    ring, outline, radius = style(cross, "boxShadow", "outlineStyle", "borderTopRightRadius")
    assert "inset" in ring and outline == "none" and radius != "0px"


def test_an_icon_button_takes_a_tint_and_no_shadow(page, live_server, ui_world):
    start(page, live_server, ui_world)
    for path, name in (
        ("/projects?view=list", "List actions"),
        (f"/operations/{ui_world['operations'][0].pk}?view=form", "Record actions"),
    ):
        go(page, live_server, path)
        gear = page.get_by_role("button", name=name)
        assert hovered(page, gear)[0] == "none", name
        assert style(gear, "backgroundColor") != ["rgba(0, 0, 0, 0)"], name


PRESSED = ("filter", "boxShadow", "backgroundColor", "color")


def pressed(page: Page, button: Locator) -> None:
    """Pressed looks different from under the pointer, and keeps its border."""
    button.hover()
    page.wait_for_timeout(300)
    over = style(button, *PRESSED)
    page.mouse.down()
    page.wait_for_timeout(300)
    down = style(button, *PRESSED)
    page.mouse.move(0, 600)  # let go elsewhere, so nothing happens
    page.mouse.up()
    page.keyboard.press("Escape")  # a menu opens already on the way down
    assert down != over, (button, over)
    if "0px 0px 0px 1px" in over[1]:
        assert "0px 0px 0px 1px" in down[1], (over, down)


def test_pressed_looks_pressed(page, live_server, ui_world):
    start(page, live_server, ui_world)
    go(page, live_server, f"/projects/{ui_world['prod'].project_id}?view=form")
    pressed(page, page.get_by_role("button", name="Record actions"))
    pressed(page, page.get_by_role("button", name="Edit", exact=True))
    pressed(page, page.locator("header").get_by_role("button", name="Search", exact=True))
    page.context.clear_cookies()
    page.goto(live_server.url + "/accounts/login/")
    pressed(page, page.get_by_role("button", name="Sign in"))
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(live_server.url + "/accounts/logout/")
    pressed(page, page.get_by_role("link", name="Stay in SHISO"))


def test_labels_and_rows_are_those_of_a_form(page, live_server, ui_world):
    start(page, live_server, ui_world)
    page.set_viewport_size({"width": 1440, "height": 900})
    event = AuditEvent.objects.exclude(detail={}).order_by("-pk")[0]
    go(page, live_server, f"/audit-log/{event.pk}?view=form")
    expect(page.locator("section[aria-label=Detail]")).to_be_visible()
    groups: list[list[dict[str, Any]]] = page.evaluate("""() => {
      const read = root => [...root.querySelectorAll('dt')].map(t => {
        const s = getComputedStyle(t), d = t.nextElementSibling.getBoundingClientRect();
        const r = t.getBoundingClientRect();
        return {weight: s.fontWeight, colour: s.color, top: r.top,
          first: r.top + parseFloat(s.paddingTop), value: d.left - r.left};
      });
      return [read(document.querySelector('[data-record-sheet] [data-grid] dl')),
              read(document.querySelector('section[aria-label=Detail]'))];
    }""")
    left, right = groups
    assert {(r["weight"], r["colour"]) for r in left} == {(r["weight"], r["colour"]) for r in right}
    assert left[0]["first"] == pytest.approx(right[0]["first"], abs=0.5), groups
    assert left[1]["top"] - left[0]["top"] == pytest.approx(
        right[1]["top"] - right[0]["top"], abs=0.5
    )
    assert abs(left[0]["value"] - right[0]["value"]) <= 24, groups  # each its longest label


def test_on_a_phone_a_value_stands_by_its_label_and_a_line_starts_with_its_entries(
    page, live_server, ui_world
):
    start(page, live_server, ui_world)
    operation = ui_world["operations"][0]
    Operation.objects.filter(pk=operation.pk).update(
        result={"checks": [{"name": "disk"}, {"name": "memory"}], "exit_code": 0, "host": 1}
    )
    page.set_viewport_size({"width": 375, "height": 900})
    go(page, live_server, f"/operations/{operation.pk}?view=form")
    page.get_by_role("tab", name="Technical details").click()
    result = page.locator("section[aria-label=Result]")
    expect(result.get_by_text("ID 1", exact=True)).to_be_visible()
    gaps: dict[str, float] = result.evaluate("""s => {
      const rows = [...s.querySelectorAll('dt')].map(t => [t, t.nextElementSibling])
        .filter(([, d]) => !d.querySelector('dl'));
      const edge = (e, side) => { const r = e.getBoundingClientRect(), c = getComputedStyle(e);
        return side === 'top' ? r.top + parseFloat(c.paddingTop)
          : r.bottom - parseFloat(c.paddingBottom); };
      const [a, b] = rows.slice(-2);
      const entry = s.querySelector('li + li'), line = getComputedStyle(entry, '::before');
      const label = entry.querySelector('dt'), own = getComputedStyle(label);
      return {pair: edge(a[1], 'top') - edge(a[0], 'bottom'),
        between: edge(b[0], 'top') - edge(a[1], 'bottom'),
        line: entry.getBoundingClientRect().left + parseFloat(line.marginLeft),
        label: label.getBoundingClientRect().left + parseFloat(own.paddingLeft),
        drawn: parseFloat(line.borderTopWidth)};
    }""")
    assert gaps["pair"] <= gaps["between"] / 2, gaps
    assert gaps["drawn"] == 1 and abs(gaps["line"] - gaps["label"]) <= 1, gaps


def test_one_distance_from_a_title_to_what_follows_it(page, live_server, ui_world):
    start(page, live_server, ui_world)
    vault.store(ui_world["users"]["administrator"], "smtp.password", "a-test-value")
    secret = Secret.objects.get(name="smtp.password")
    follows = """e => {
      const title = e.matches('h1') ? e : e.querySelector('h1, [aria-current]');
      const range = document.createRange(); range.selectNodeContents(title);
      const end = Math.max(...[...range.getClientRects()].map(r => r.right));
      const top = title.getBoundingClientRect();
      const glyphs = [...document.querySelectorAll('#main svg, [data-page-frame] svg')]
        .map(s => s.getBoundingClientRect()).filter(r => r.width && r.left >= end
          && r.top < top.bottom && r.bottom > top.top).map(r => r.left - end);
      return Math.min(...glyphs);
    }"""
    found = {}
    go(page, live_server, "/projects?view=list")
    found["list"] = page.locator("[data-page-frame]").evaluate(follows)
    go(page, live_server, f"/operations/{ui_world['operations'][0].pk}?view=form")
    found["record"] = page.locator("[data-page-frame]").evaluate(follows)
    go(page, live_server, f"/projects/{ui_world['prod'].project_id}?view=form")
    page.get_by_role("button", name="Edit", exact=True).click()
    expect(page.get_by_role("button", name="Discard changes")).to_be_visible()
    found["edit"] = page.locator("[data-page-frame]").evaluate(follows)
    go(page, live_server, f"/secrets/{secret.pk}?view=form")
    found["help"] = page.locator("[data-title-stack]").evaluate(follows)
    assert max(found.values()) - min(found.values()) <= 2, found
