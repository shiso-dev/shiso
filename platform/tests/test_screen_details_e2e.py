"""Small things a person sees: buttons in fields, tabs, technical details, the header's right
end, pages with a list at the side."""

from typing import Any

import pytest
from playwright.sync_api import Locator, Page, expect

from base.tests.outbox_helpers import committed
from fleet.operations.models import Operation, PlanRevision

from .test_frame_and_trail_e2e import box, go, start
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
    assert "WhereNone" in named["Latest plan"]["text"]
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


RIGHT_END = """() => {
  const all = [...document.querySelector('header').querySelectorAll('a, button')].filter(e =>
    e.getBoundingClientRect().width && /^(Inbox|Attention|Search$|Theme|Account)/.test(
      e.getAttribute('aria-label') || e.textContent.trim()));
  return all.map(e => { const r = e.getBoundingClientRect();
    const seen = [...e.querySelectorAll('svg, span, kbd')].map(c => c.getBoundingClientRect())
      .filter(c => c.width);
    return {x: r.left, end: r.right, height: r.height, from: Math.min(...seen.map(c => c.left)),
      to: Math.max(...seen.map(c => c.right))};
  }).sort((a, b) => a.x - b.x);
}"""


@pytest.mark.parametrize("width", [1280, 1800])
def test_the_right_end_of_the_header_is_even(page, live_server, ui_world, width):
    start(page, live_server, ui_world)
    page.set_viewport_size({"width": width, "height": 900})
    go(page, live_server, "/projects?view=list")
    ends = page.evaluate(RIGHT_END)
    assert len(ends) == 5, ends
    assert len({e["height"] for e in ends}) == 1, ends
    gaps = [b["x"] - a["end"] for a, b in zip(ends, ends[1:], strict=False)]
    assert max(gaps) - min(gaps) <= 1, gaps
    seen = [b["from"] - a["to"] for a, b in zip(ends, ends[1:], strict=False)]
    assert max(seen) - min(seen) <= 4, seen
    account = page.get_by_role("button", name="Account menu")
    assert style(account, "backgroundColor") == ["rgba(0, 0, 0, 0)"]
    caps = page.get_by_role("button", name="Search", exact=True).locator("kbd")
    assert all(style(caps.nth(i), "borderTopWidth") == ["0px"] for i in range(caps.count()))
    assert style(caps.first.locator("xpath=.."), "borderTopWidth") == ["1px"]
    attention = page.get_by_role("link", name="Attention")
    pill = attention.locator("span").last
    places = []
    for count in ("", "1", "42", "295"):
        pill.evaluate("(e, t) => { e.textContent = t; }", count)
        places.append((box(attention)["x"], box(attention)["width"]))
    assert len(set(places)) == 1, places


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
    go(page, live_server, "/projects?view=list")
    attention = page.get_by_role("link", name="Attention")
    attention.locator("span").last.evaluate("e => { e.textContent = '295'; }")
    account = box(page.get_by_role("button", name="Account menu"))
    assert account["y"] < box(attention)["y"] + box(attention)["height"]  # one row
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
