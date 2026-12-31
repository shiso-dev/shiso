"""The pages of Settings, Projects, in a real browser: what only a laid out page can show."""

import pytest
from playwright.sync_api import expect

from base.configuration.values import forget
from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from base.tests.outbox_helpers import committed

from .test_u4a_e2e import authenticate
from .test_web_e2e import page as page  # noqa: F401

pytestmark = [pytest.mark.e2e, committed]

LAST = "Repositories a person may add in one day"
FIRST = "Maximum repository size (GB)"


@pytest.fixture(autouse=True)
def _fresh_cache():
    forget()
    yield
    forget()


@pytest.fixture
def code_page(page, live_server):  # noqa: F811
    ensure_roles()
    authenticate(page, live_server, make_admin("pages-e2e"))

    def open_at(fragment: str = "", width: int = 1440, height: int = 900):
        page.set_viewport_size({"width": width, "height": height})
        page.goto(f"{live_server.url}/settings/code{fragment}")
        expect(box(page, FIRST)).to_be_visible()
        return page

    return open_at


def box(page, label: str):  # noqa: F811
    return page.get_by_role("textbox", name=label, exact=True)


def place(locator) -> tuple[int, int, int, int]:
    found = locator.bounding_box()
    return tuple(round(found[key]) for key in ("x", "y", "width", "height"))


def test_an_address_that_names_a_field_shows_it_and_puts_the_focus_in_it(code_page):
    page = code_page("#field=source__new_repositories_per_day", width=1280, height=420)
    expect(box(page, LAST)).to_be_focused()
    expect(box(page, LAST)).to_be_in_viewport()
    # once, when the page is drawn: later the person's own place counts
    box(page, FIRST).click()
    page.keyboard.type("7")
    expect(box(page, FIRST)).to_be_focused()


def test_typing_and_a_refusal_move_nothing(code_page):
    page = code_page()
    save = page.get_by_role("button", name="Save changes")
    still = [box(page, FIRST), box(page, LAST), save, page.get_by_role("button", name="Discard")]
    before = [place(each) for each in still]
    box(page, FIRST).fill("500")  # outside the suggested range: a line appears under the field
    expect(page.get_by_text("outside the suggested range")).to_be_visible()
    assert [place(each) for each in still] == before
    box(page, FIRST).fill("-1")
    save.click()
    expect(page.get_by_text("The value must be at least")).to_be_visible()
    assert [place(each) for each in still] == before


def test_on_a_phone_the_fields_stand_in_one_column_and_save_stays_in_view(code_page):
    page = code_page(width=375, height=700)
    fields = page.get_by_role("main").get_by_role("textbox")
    lefts = {place(fields.nth(i))[0] for i in range(fields.count())}
    assert len(lefts) == 1
    expect(box(page, LAST)).to_have_attribute("inputmode", "numeric")
    box(page, LAST).scroll_into_view_if_needed()
    expect(page.get_by_role("button", name="Save changes")).to_be_in_viewport()


def test_the_help_of_a_field_opens_and_closes_with_the_keyboard(code_page):
    page = code_page()
    mark = page.get_by_role("button", name=f"Help: {FIRST}")
    mark.focus()
    page.keyboard.press("Enter")
    text = page.get_by_role("tooltip").get_by_text("A repository larger than this is not fetched.")
    expect(text.first).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.get_by_role("tooltip")).to_have_count(0)


def test_the_browsers_back_with_changes_asks_and_stay_keeps_them(code_page, live_server):
    page = code_page()
    page.goto(f"{live_server.url}/security")
    expect(page.get_by_label("Longest sign-in (hours)")).to_be_visible()
    # inside the app, so that Back is the app's own to stop
    page.get_by_role("tab", name="Code", exact=True).click()
    box(page, FIRST).fill("7")
    page.go_back()
    question = page.get_by_role("dialog")
    for name in ("Save", "Stay", "Discard"):
        expect(question.get_by_role("button", name=name, exact=True)).to_be_visible()
    question.get_by_role("button", name="Stay", exact=True).click()
    expect(question).to_have_count(0)
    expect(page).to_have_url(f"{live_server.url}/settings/code")
    expect(box(page, FIRST)).to_have_value("7")


def test_tab_goes_from_field_to_field_in_the_order_one_reads(code_page):
    page = code_page()
    fields = page.get_by_role("main").get_by_role("textbox")
    fields.first.focus()
    for place_in_order in range(1, fields.count()):
        page.keyboard.press("Tab")
        expect(fields.nth(place_in_order)).to_be_focused()
