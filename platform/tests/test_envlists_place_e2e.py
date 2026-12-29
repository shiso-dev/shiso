"""Edit, Discard and Save leave the person where they are, on pages as long as they are."""

from typing import Any

import pytest
from playwright.sync_api import expect

from base.tenancy.models import Environment
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import make_admin
from base.tests.outbox_helpers import committed

from .test_envlists_repair_e2e import EDIT, SLOW, focused, press, scroll, sign_in
from .test_web_e2e import page as page  # noqa: F401

pytestmark = [pytest.mark.e2e, committed]

SIZES = [(1440, 500), (1800, 500), (375, 812)]
# What is on the screen, by its words; with `want`, where the same words are now.
MARK = """(want) => {
  const line = document.querySelector('[data-page-frame]').getBoundingClientRect().bottom;
  const list = [...document.querySelectorAll('main :is(dt, label, tbody tr a, h2, h3)')]
    .filter(e => e.offsetWidth && !e.closest('[data-page-frame]'))
    .map(e => [e.innerText.trim().split('\\n')[0].replace(/[*:]/g, '').trim(),
      e.getBoundingClientRect().top]).filter(x => x[0] && !x[0].includes('Renamed'));
  if (want) return list.filter(x => x[0] === want[0]).map(x => x[1])
    .sort((a, b) => Math.abs(a - want[1]) - Math.abs(b - want[1]))[0] ?? null;
  return list.find(x => x[1] > line && x[1] < innerHeight - 30) ?? null; }"""
AT_END = "document.documentElement.scrollHeight - innerHeight - scrollY"
ON_EDIT = "document.activeElement.innerText === 'Edit'"


def settle(page: Any) -> None:
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(500)


def stays(page: Any, mark: list[Any], step: str) -> None:
    """The row is where it was; only a page that is now too short may end at its end."""
    settle(page)
    now = page.evaluate(MARK, mark)
    assert now is not None, (step, mark)
    if abs(now - mark[1]) > 2:
        assert now > mark[1] and page.evaluate(AT_END) <= 1, (step, mark, now)


def place(page: Any, to: int) -> list[Any]:
    scroll(page, to)
    mark: list[Any] = page.evaluate(MARK, None)
    assert mark, "nothing to measure"
    return mark


def type_in(field: Any, value: str) -> None:
    """As `fill()`, but without its scroll to the field."""
    field.evaluate(
        """(e, v) => {
          Object.getOwnPropertyDescriptor(e.constructor.prototype, 'value').set.call(e, v);
          e.dispatchEvent(new Event('input', {bubbles: true}));
        }""",
        value,
    )


def round_trip(page: Any, field: str, to: int) -> None:
    edit = page.get_by_role("button", **EDIT)
    expect(edit).to_be_visible(timeout=SLOW)
    settle(page)
    discard = page.get_by_role("button", name="Discard changes")
    for n in (1, 2):
        for end in ("Discard", "Save"):
            step = f"{n} {end}"
            mark = place(page, to)
            assert page.evaluate("scrollY") > 0, "the page does not scroll"
            press(page, edit)
            expect(discard).to_be_visible()
            stays(page, mark, step + " Edit")
            now = focused(page)
            if now["tag"] != "FORM":  # no field in view: the form around the sheet
                assert now["inside"], (step, now)
                assert now["line"] - 1 <= now["top"] and now["bottom"] <= now["page"] + 1, now
            if end == "Save":
                type_in(page.get_by_role("textbox", name=field, exact=True), f"Renamed{n}")
                mark = place(page, to)
                press(page, page.get_by_role("button", name="Save changes"))
            else:
                mark = place(page, to)
                press(page, discard)
            expect(edit).to_be_visible(timeout=SLOW)
            expect(discard).to_have_count(0)
            stays(page, mark, step)
            expect(edit).to_be_focused()
            was = page.evaluate("scrollY")
            settle(page)
            assert page.evaluate("scrollY") == was, step


def many(world: Any) -> None:  # noqa: F811
    for n in range(25):
        Environment.objects.create(
            project=world.a1, client=world.a, name=f"t{n:02}", kind="staging"
        )


@pytest.mark.parametrize("size", SIZES, ids=lambda s: str(s[0]))
@pytest.mark.parametrize("of", ["long", "short", "environment", "person", "client"])
def test_the_page_stays(page, live_server, world, of, size):  # noqa: F811
    field, to = "Name", 300
    if of == "long":
        many(world)
        path, to = f"/projects/{world.a1.pk}", 500
    elif of == "short":
        path = f"/projects/{world.a1.pk}"
    elif of == "environment":
        path = f"/environments/{world.envs['A1-stg'].pk}"
    elif of == "client":
        path = f"/clients/{world.a.pk}"
    else:
        path, field = f"/access/{make_admin('other-admin').pk}", "First name"
    sign_in(page, live_server, path, size)
    round_trip(page, field, to)


BOX = """() => [...document.querySelectorAll('main textarea')].filter(e => e.offsetWidth).at(-1)
  .getBoundingClientRect().top"""
MIDDLE = f"scrollBy(0, ({BOX})() - innerHeight * .5)"


@pytest.mark.parametrize("size", [(1440, 900), (375, 812)], ids=lambda s: str(s[0]))
@pytest.mark.parametrize("writing", [True, False], ids=["writing", "written"])
def test_a_note_keeps_its_place(page, live_server, world, writing, size):  # noqa: F811
    many(world)
    sign_in(page, live_server, f"/projects/{world.a1.pk}", size)
    edit = page.get_by_role("button", **EDIT)
    expect(edit).to_be_visible(timeout=SLOW)
    settle(page)
    page.get_by_role("button", name="Log note").first.click()
    box = page.locator("main textarea:visible").last
    box.fill("A note for the customer")
    settle(page)

    def at() -> float:
        page.evaluate(MIDDLE)
        if writing:
            box.evaluate("e => e.focus({preventScroll: true})")
        else:
            box.evaluate("e => e.blur()")
        return float(page.evaluate(BOX))

    def kept(top: float, step: str) -> None:
        settle(page)
        now = page.evaluate(BOX)
        assert abs(now - top) <= 2 or (now > top and page.evaluate(AT_END) <= 1), (step, top, now)

    for end in ("Discard changes", "Save changes"):
        top = at()
        press(page, edit)
        expect(page.get_by_role("button", name="Discard changes")).to_be_visible()
        kept(top, "Edit")
        if end == "Save changes":
            type_in(page.get_by_role("textbox", name="Name", exact=True), "Renamed")
        top = at()
        press(page, page.get_by_role("button", name=end))
        expect(edit).to_be_visible(timeout=SLOW)
        kept(top, end)
        expect(box).to_have_value("A note for the customer")


def test_a_refused_save_still_goes_to_its_message(page, live_server, world):  # noqa: F811
    many(world)
    sign_in(page, live_server, f"/projects/{world.a1.pk}", (1440, 500))
    expect(page.get_by_role("button", **EDIT)).to_be_visible(timeout=SLOW)
    settle(page)
    press(page, page.get_by_role("button", **EDIT))
    type_in(page.get_by_role("textbox", name="Name", exact=True), "")
    scroll(page, 500)
    press(page, page.get_by_role("button", name="Save changes"))
    expect(page.get_by_role("alert")).to_be_visible()
    settle(page)
    assert page.evaluate(
        "Boolean(document.activeElement.closest('[data-record-sheet], [role=alert]'))"
    ), focused(page)
    alert = page.get_by_role("alert").first.bounding_box()
    field = focused(page)
    assert 0 <= field["top"] < 500 or 0 <= alert["y"] < 500, (field, alert)
