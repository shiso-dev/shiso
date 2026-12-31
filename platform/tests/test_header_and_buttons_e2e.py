"""The form header and its buttons in a real browser."""

from typing import Any

import pytest
from playwright.sync_api import Page, expect

from base.accounts.models import User
from base.mail_server.models import MailServer
from base.tests.outbox_helpers import committed
from base.view_engine import declarations as nodes
from base.view_engine.registry import declarations

from .test_frame_and_trail_e2e import box, consultant, go, start
from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_web_e2e import page as page  # noqa: PLC0414

pytestmark = [pytest.mark.e2e, committed]


def declared_buttons(node: Any) -> bool:
    """The form names a button or a step tracker for its header's second row."""
    header = next((c for c in node.children if isinstance(c, nodes.Header)), None)
    return header is not None and any(
        (isinstance(c, nodes.Button) and c.kind != "menu")
        or getattr(c, "widget", "") == "statusbar"
        for c in header.children
    )


def records(page: Page, live_server: Any) -> list[tuple[Any, str]]:
    """One record of every form that has one here."""
    MailServer.objects.create(name="Out", host="smtp.example.com")
    found = []
    for declaration in declarations().values():
        response = page.request.get(live_server.url + declaration.endpoint)
        rows = response.json().get("results") if response.ok else None
        if rows:
            # the Administrator role is fixed: take a row that can be edited where there is one
            editable = [r for r in rows if r.get("actions", {}).get("edit", {}).get("allowed")]
            found.append(
                (declaration, f"{declaration.route}/{(editable or rows)[0]['id']}?view=form")
            )
    return found


def overlaps(page: Page) -> list[str]:
    """Pairs of controls of the page's frame that lie over each other."""
    found: list[str] = page.evaluate("""() => {
      const all = [...document.querySelectorAll('[data-page-frame] :is(a, button)')]
        .map(e => [e.getAttribute('aria-label') || e.textContent, e.getBoundingClientRect()])
        .filter(([, r]) => r.width && r.height);
      return all.flatMap(([a, r], i) => all.slice(i + 1)
        .filter(([, s]) => r.left < s.right - 1 && s.left < r.right - 1
          && r.top < s.bottom - 1 && s.top < r.bottom - 1)
        .map(([b]) => `${a} / ${b}`));
    }""")
    return found


def places(page: Page) -> tuple[float, dict[str, float]]:
    buttons = page.locator("#record-buttons button:visible")
    return box(page.locator("main article section").first)["y"], {
        buttons.nth(i).inner_text(): box(buttons.nth(i))["x"] for i in range(buttons.count())
    }


@pytest.mark.parametrize("width", [1440, 375])
def test_nothing_moves_on_edit_and_a_form_without_buttons_has_one_row(
    page, live_server, ui_world, width
):
    start(page, live_server, ui_world)
    page.set_viewport_size({"width": width, "height": 900})
    edited: list[str] = []
    bare: list[str] = []
    for declaration, path in records(page, live_server):
        go(page, live_server, path)
        frame = box(page.locator("[data-page-frame]"))["height"]
        if not declared_buttons(declaration.form):
            bare.append(declaration.model)
            # on a phone: the parent's touch target above the name's row, two lines and no more
            assert frame < (72 if width == 375 else 50), (declaration.model, frame)
        edit = page.locator("#record-buttons button", has_text="Edit")
        if not edit.count() or edit.first.get_attribute("aria-disabled") == "true":
            continue
        card, buttons = places(page)
        edit.first.click()
        expect(page.get_by_role("button", name="Discard changes")).to_be_visible()
        after_card, after = places(page)
        assert abs(box(page.locator("[data-page-frame]"))["height"] - frame) < 1, path
        # Edit has turned into Save and Discard: the record's other buttons are not shown
        assert list(after) == ["Save", "Discard"], (path, after)
        assert abs(after["Save"] - buttons["Edit"]) < 1, (path, buttons, after)
        assert overlaps(page) == [], path
        assert abs(after_card - card) < 1, (path, card, after_card)
        edited.append(declaration.model)
        page.get_by_role("button", name="Discard changes").click()
    print("edited", edited, "bare", bare)
    assert {"tenancy.Client", "tenancy.Environment", "accounts.User", "accounts.Role"} <= set(
        edited
    )
    assert bare


def test_a_consultant_sees_no_action_of_another_role(page, live_server, ui_world):
    start(page, live_server, ui_world)
    page.context.clear_cookies()
    person: User = consultant(ui_world)
    authenticate(page, live_server, person)
    prod = ui_world["prod"]
    for path in (
        f"/clients/{prod.client_id}?view=form",
        f"/projects/{prod.project_id}?view=form",
        f"/environments/{prod.pk}?view=form",
        f"/operations/{ui_world['operations'][0].pk}?view=form",
    ):
        go(page, live_server, path)
        expect(page.locator("#record-buttons [aria-disabled=true]")).to_have_count(0)
        expect(page.get_by_role("button", name="Record actions")).to_have_count(0)


def test_an_operation_offers_no_delete(page, live_server, ui_world):
    start(page, live_server, ui_world)
    go(page, live_server, f"/operations/{ui_world['operations'][0].pk}?view=form")
    page.get_by_role("button", name="Record actions").click()
    expect(page.get_by_role("menuitem")).to_have_text(["Clear history"])


def test_a_new_page_holds_no_section_that_needs_a_saved_record(page, live_server, ui_world):
    start(page, live_server, ui_world)
    for declaration in declarations().values():
        page.goto(f"{live_server.url}{declaration.route}/new")
        expect(page.locator("main h1")).to_be_visible(timeout=15000)
        main = page.locator("main")
        expect(main).not_to_contain_text("to give access")
        expect(main).not_to_contain_text("Save the ")
