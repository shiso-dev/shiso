# ruff: noqa: E501 (the measures in the page are JavaScript)
"""The lines of a table stand in reading where they stand in Edit (decisions 0223 and owner 31 Dec):
"Add person" is there in both, and at 375 a line has one layout."""

from typing import Any

import pytest
from playwright.sync_api import Page, expect

from base.tenancy.models import Client, ClientContact
from base.tests.outbox_helpers import committed

from .screen_rules import places
from .test_one_form_review_e2e import edit, go
from .test_one_form_review_e2e import signed_in as signed_in
from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]

WIDTHS = (1440, 375)

# Each line of the table from the table's top: its box, and per value its label, where its words
# start and where its room ends; then the Add button and the line under the row that holds it.
LINES_JS = r"""() => {
  const table = document.querySelector('main article table'), top = table.getBoundingClientRect().top;
  const px = v => Math.round(v), box = e => e.getBoundingClientRect();
  const words = label => {
    for (let n = label.nextSibling; n; n = n.nextSibling) {
      if (n.nodeType === 3 && n.textContent) { const r = document.createRange(); r.selectNodeContents(n); return [px(box(r).left), getComputedStyle(label.parentElement).fontSize]; }
      const input = n.nodeType === 1 && (n.matches('input, textarea') ? n : n.querySelector('input, textarea'));
      if (input) { if (!input.value) return null; const s = getComputedStyle(input); return [px(box(input).left + parseFloat(s.paddingLeft) + parseFloat(s.borderLeftWidth)), s.fontSize]; }
    }
    return null;
  };
  const add = [...table.querySelectorAll('button')].find(b => b.textContent.startsWith('Add '));
  return {
    rows: [...table.querySelectorAll('tbody tr')].map(tr => [px(box(tr).top - top), px(box(tr).height)]),
    values: [...table.querySelectorAll('tbody .phone-label')].filter(l => box(l).width).map(l =>
      [l.textContent, px(box(l).left), px(box(l).top - top), words(l), px(box(l.parentElement).right)]),
    add: add && [px(box(add).left), px(box(add).top - top), px(box(add).width), px(box(add).height),
                 getComputedStyle(add.closest('tr')).borderBottomWidth],
  };
}"""


def people(client: Client) -> None:
    ClientContact.objects.create(
        client=client, name="Layla Haddad", email="layla@harbour.example.com", role="Head of IT"
    )
    ClientContact.objects.create(client=client, name="Omar Said", email="omar@harbour.example.com")


def rows(page: Page) -> Any:
    return page.locator("main article table tbody tr:not([data-add])")


@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("filled", (True, False))
def test_edit_moves_nothing_of_the_lines(signed_in, live_server, ui_world, width, filled):
    page = signed_in
    client = ui_world["prod"].client
    if filled:
        people(client)
    go(page, live_server, f"/clients/{client.pk}", width)
    add = page.get_by_role("button", name="Add person")
    add.wait_for()
    before, lines = places(page), page.evaluate(LINES_JS)
    edit(page)
    page.get_by_role("textbox", name="Row 1 Name" if filled else "Name", exact=True).wait_for()
    assert page.evaluate(LINES_JS) == lines
    assert places(page) == before
    if not filled:
        expect(page.locator("main article table tbody")).to_contain_text("No people yet.")
    if width == 375:
        assert lines["add"][4] == "0px", "one line between the last row and the button, none below"
        assert page.evaluate(CUT_JS) == []


LONG_EMAILS = (
    "layla.al-harthy.procurement@acme-trading.example.com",
    "nadia.phone@acme-trading.example.com",
)
# every value of the table that is wider than its cell, or does not fit the box it is typed in (a
# box reaches past its cell by the room a field has around a line, which cuts nothing)
CUT_JS = r"""() => [...document.querySelectorAll('main article table tbody :is(td, input, textarea)')]
  .filter(e => e.scrollWidth > e.clientWidth + 1 ||
    (e.tagName !== 'TD' && e.scrollHeight > e.clientHeight + 1))
  .map(e => e.value ?? e.textContent)"""


@pytest.mark.parametrize("width", WIDTHS)
def test_a_long_value_of_a_line_stands_the_same_in_edit(signed_in, live_server, ui_world, width):
    page = signed_in
    client = ui_world["prod"].client
    for number, email in enumerate(LONG_EMAILS):
        ClientContact.objects.create(client=client, name=f"Person {number}", email=email)
    go(page, live_server, f"/clients/{client.pk}", width)
    page.get_by_role("button", name="Add person").wait_for()
    read = places(page), page.evaluate(LINES_JS)
    assert page.evaluate(CUT_JS) == []

    def stands() -> None:
        page.wait_for_load_state("networkidle")
        assert page.evaluate(LINES_JS) == read[1]
        assert places(page) == read[0]
        assert page.evaluate(CUT_JS) == []

    edit(page)
    email = page.get_by_role("textbox", name="Row 1 Email")
    email.wait_for()
    stands()
    expect(email).to_have_attribute("inputmode", "email")
    page.get_by_role("button", name="Discard changes").click()
    page.get_by_role("button", name="Edit", exact=True).wait_for()
    stands()
    edit(page)
    # Enter saves, as in an input, and no line break gets in
    email.fill(f"x{LONG_EMAILS[0][1:]}")
    email.press("Enter")
    page.get_by_role("button", name="Edit", exact=True).wait_for()
    stands()
    assert ClientContact.objects.get(client=client, name="Person 0").email.startswith("xayla")


@pytest.mark.parametrize("width", WIDTHS)
def test_add_person_pressed_while_reading_starts_edit(signed_in, live_server, ui_world, width):
    page = signed_in
    client = ui_world["prod"].client
    people(client)
    go(page, live_server, f"/clients/{client.pk}", width)
    page.get_by_role("button", name="Add person").click()
    new = page.get_by_role("textbox", name="Row 3 Name")
    expect(new).to_be_focused()
    page.wait_for_load_state("networkidle")
    expect(new).to_be_focused()
    expect(rows(page)).to_have_count(3)
    page.get_by_role("button", name="Discard changes").click()
    expect(rows(page)).to_have_count(2)
    edit(page)
    page.get_by_role("textbox", name="Row 1 Name").wait_for()
    expect(rows(page)).to_have_count(2)


@pytest.mark.parametrize("width", WIDTHS)
def test_who_may_only_read_has_no_button_and_no_room(page, live_server, ui_world, width):
    authenticate(page, live_server, ui_world["users"]["developer"])
    client = ui_world["prod"].client
    people(client)
    go(page, live_server, f"/clients/{client.pk}", width)
    expect(rows(page)).to_have_count(2)
    expect(page.get_by_role("button", name="Add person")).to_have_count(0)
    expect(page.locator("main article table th", has_text="Row actions")).to_have_count(0)
    expect(page.locator("main article table tbody tr[data-add]")).to_have_count(0)
