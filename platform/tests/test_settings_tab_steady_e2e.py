"""The tab Settings keeps still while typing where a note stands under the value, and a tab that is
one table of the same name says it once."""

import pytest
from playwright.sync_api import expect

from base.configuration.values import forget
from base.tests.outbox_helpers import committed

from .test_settings_tab_e2e import UPLOAD, box, panel, place, press, set_value
from .test_settings_tab_e2e import world as world
from .test_web_e2e import page as page  # noqa: F401

pytestmark = [pytest.mark.e2e, committed]

NOTE = "A server's own value counts first."
NEXT = "Warn before Odoo Enterprise ends (days)"


@pytest.fixture(autouse=True)
def _fresh_cache():
    forget()
    yield
    forget()


@pytest.mark.parametrize("width", [1440, 375])
def test_a_warning_above_the_note_moves_nothing(page, world, width):  # noqa: F811
    set_value(world, "backup.upload_limit", world["client"], "2000")
    world["go"](f"/clients/{world['client'].pk}#tab=settings", width)
    press(page, "Edit")
    expect(panel(page).get_by_text(NOTE, exact=True)).to_be_visible()
    places = [panel(page).get_by_text(each, exact=True) for each in (NOTE, NEXT)]
    before = [place(each) for each in places]
    for typed, said in (("200000", "You can still save it."), ("-5", "must be at least")):
        box(page, UPLOAD).fill(typed)
        expect(panel(page).get_by_text(said)).to_be_visible()
        assert [place(each) for each in places] == before, typed
    wide = page.evaluate("document.documentElement.scrollWidth")
    assert wide <= width, "the page scrolls sideways"


def test_the_tab_people_says_its_name_once(page, world):  # noqa: F811
    world["go"](f"/clients/{world['client'].pk}")
    caption = panel(page).get_by_role("table").locator("caption")
    expect(caption).to_have_text("People")  # for screen readers
    assert caption.evaluate("e => e.getBoundingClientRect().height") <= 1
