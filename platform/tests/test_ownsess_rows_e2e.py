# ruff: noqa: E501 (the measures in the page are JavaScript)
"""The rows of Sessions and Trusted browsers on a desktop: one column of buttons at the end of
both tables, and a row with the badge on the same line as the others."""

from datetime import timedelta

import pytest
from django.utils import timezone
from playwright.sync_api import expect

from base.accounts.models import TrustedBrowser, hash_token
from base.tests.outbox_helpers import committed

from .test_ownsess_e2e import END_FIREFOX, open_security, sign_in
from .test_u4a_e2e import ui_world as ui_world
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]

# for every row button: how far it ends from the padded end of its cell, how far the cell ends
# from the table's end, where it ends on the page, and the room beside it in its column
ENDS_JS = """() => [...document.querySelectorAll('main tbody td:last-child button')].map(button => {
  const cell = button.closest('td'), box = button.getBoundingClientRect(), outer = cell.getBoundingClientRect();
  return { inset: outer.right - parseFloat(getComputedStyle(cell).paddingRight) - box.right,
    table: cell.closest('table').getBoundingClientRect().right - outer.right,
    right: box.right, spare: outer.width - box.width };
})"""
# the top of every text in the row of this browser, the badge aside
LINE_JS = """row => [...row.querySelectorAll('td')].flatMap(cell =>
  [...cell.childNodes].filter(node => node.nodeType === 3 && node.textContent.trim()).map(node => {
    const range = document.createRange();
    range.selectNodeContents(node);
    return range.getBoundingClientRect().top;
  }))"""


@pytest.mark.parametrize("width", [1280, 1440, 1800])
def test_the_row_buttons_end_both_tables_in_one_line(page, live_server, ui_world, width):
    user = ui_world["users"]["administrator"]
    TrustedBrowser.objects.create(
        user=user,
        token_hash=hash_token("rows-browser"),
        label="Safari on iPhone",
        expires_at=timezone.now() + timedelta(days=30),
    )
    sign_in(page, live_server, user)
    open_security(page, live_server, width)
    expect(page.get_by_role("button", name="Forget Safari on iPhone")).to_be_visible()
    ends = page.evaluate(ENDS_JS)
    assert len(ends) == 3  # two sessions elsewhere and one trusted browser
    for end in ends:
        assert abs(end["inset"]) < 1 and abs(end["table"]) < 1, ends
        assert end["spare"] < 100, ends
    assert max(end["right"] for end in ends) - min(end["right"] for end in ends) < 1, ends
    here = page.get_by_role("region", name="Sessions list").locator("tbody tr").first
    expect(page.get_by_role("button", name=END_FIREFOX)).to_be_visible()
    tops = here.evaluate(LINE_JS)
    assert len(tops) == 4 and max(tops) - min(tops) < 1, tops
