# ruff: noqa: E501  (the page scripts are one JavaScript line per statement)
"""U6d in the built browser app: record-form inputs are quiet in edit mode (they look like the
read value until hovered or focused), the record's name is the form's big title with a kind line,
and a person's permissions lay out in two columns."""

from pathlib import Path

import pytest
from playwright.sync_api import expect

from base.accounts.models import Role, User
from base.tests.outbox_helpers import committed

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled, ui_gates
from .test_u5c2c_e2e import token
from .test_u6a_e2e import open_person, sign_in
from .test_web_e2e import page as page
from .ui_select import select_button

pytestmark = [pytest.mark.e2e, committed]
OUT = Path(__file__).resolve().parents[2] / ".tmp/u6d"
WIDTHS = [1280]
EDITABLE = "main article :is(input, textarea, [role=combobox], button[aria-haspopup])"

FORMS = {
    "environment": lambda w: f"/environments/{w['prod'].pk}",  # a select and a reference
    "person": lambda w: f"/access/{w['users']['developer'].pk}",  # plain text
}


def at_rest(page) -> None:
    """Editing focuses the name; let go of it and of the pointer, and let the colours settle."""
    page.wait_for_timeout(400)  # editing focuses the name a moment after it opens
    page.evaluate("document.activeElement && document.activeElement.blur()")
    page.mouse.move(0, 0)
    page.wait_for_timeout(350)


def line(field) -> str:
    return str(field.evaluate("e => getComputedStyle(e).borderBottomColor"))


def arrow(field) -> float:
    return float(field.evaluate("e => getComputedStyle(e.querySelector('svg')).opacity"))


@pytest.fixture
def named(ui_world):
    User.objects.filter(pk=ui_world["users"]["developer"].pk).update(
        first_name="Dana", last_name="Dev", email="dana@example.com"
    )


@pytest.fixture
def touch_page(page):
    context = page.context.browser.new_context(
        viewport={"width": 375, "height": 812}, has_touch=True, is_mobile=True
    )
    yield context.new_page()
    context.close()


@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("form", FORMS)
def test_the_record_name_has_a_kind_line(page, live_server, ui_world, named, form, width):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(live_server.url + FORMS[form](ui_world))
    settled(page)
    kind = page.locator("main article [data-record-kind]")
    expect(kind).to_have_text("Environment" if form == "environment" else "Person")
    heading = page.locator("main article h1").first.inner_text().lower()
    assert kind.inner_text().lower() not in heading  # never repeats a word of the title


def test_touch_screens_still_mark_the_editable_fields(touch_page, live_server, ui_world):
    authenticate(touch_page, live_server, ui_world["users"]["administrator"])
    touch_page.goto(live_server.url + FORMS["environment"](ui_world))
    settled(touch_page)
    assert touch_page.evaluate("matchMedia('(hover: none)').matches")
    touch_page.get_by_role("button", name="Edit", exact=True).click()
    at_rest(touch_page)
    strong = token(touch_page, "--border-strong", "color")
    kind = select_button(touch_page, "Environment type")
    assert line(touch_page.get_by_role("textbox", name="Name", exact=True)) == strong
    assert line(kind) == strong
    assert arrow(kind) == 1


def test_captures(page, live_server, ui_world, named):
    OUT.mkdir(exist_ok=True)
    authenticate(page, live_server, ui_world["users"]["administrator"])
    for width in WIDTHS:
        page.set_viewport_size({"width": width, "height": 900})
        for form in FORMS:
            page.goto(live_server.url + FORMS[form](ui_world))
            settled(page)
            page.screenshot(path=str(OUT / f"{form}-read-{width}.png"))
            page.get_by_role("button", name="Edit", exact=True).click()
            page.locator("main article :is(input, textarea, [role=combobox])").first.wait_for()
            page.mouse.move(0, 0)
            page.wait_for_timeout(400)
            page.screenshot(path=str(OUT / f"{form}-edit-{width}.png"))
        page.goto(live_server.url + FORMS["environment"](ui_world))
        settled(page)
        page.get_by_role("button", name="Edit", exact=True).click()
        page.get_by_role("textbox", name="Name", exact=True).hover()
        page.wait_for_timeout(400)
        page.screenshot(path=str(OUT / f"hover-{width}.png"))
        select_button(page, "Environment type").click()
        page.wait_for_timeout(400)
        page.screenshot(path=str(OUT / f"focused-select-{width}.png"))
        page.keyboard.press("Escape")
    open_person(page, live_server, ui_world["users"]["developer"].pk)
    for width in WIDTHS:
        page.set_viewport_size({"width": width, "height": 900})
        page.wait_for_timeout(300)
        page.screenshot(path=str(OUT / f"permissions-{width}.png"), full_page=True)


def test_forms_and_settings_pass_the_gates_in_both_modes(page, live_server, ui_world):
    """The owner-rule gates on the pages whose rows changed: record forms read and edited, the role form, Preferences and Security."""
    sign_in(page, live_server, ui_world)
    routes = [
        FORMS["environment"](ui_world),
        FORMS["person"](ui_world),
        "/preferences",
        "/security",
        f"/roles/{Role.objects.get(key='developer').pk}",
    ]
    failures: list[str] = []
    for width in WIDTHS:
        page.set_viewport_size({"width": width, "height": 900})
        for route in routes:
            page.goto(live_server.url + route)
            settled(page)
            ui_gates(page, route, route, width, failures)
            edit = page.get_by_role("button", name="Edit", exact=True)
            if edit.count() == 1:
                edit.click()
                page.locator(EDITABLE).first.wait_for()
                at_rest(page)
                ui_gates(page, route + " (editing)", route, width, failures)
    assert failures == [], "; ".join(failures)
