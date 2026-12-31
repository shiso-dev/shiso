"""A form that holds what is only typed has no hole while it is read, and nothing on a record's
sheet moves on Edit, Save or Discard."""

from typing import Any

import pytest
from playwright.sync_api import Locator, Page

from base.mail_server.models import MailServer
from base.tests.outbox_helpers import committed
from base.vault import services as vault
from monitoring.models import Channel

from .screen_rules import measure, places
from .test_one_form_review_e2e import go
from .test_one_form_review_e2e import signed_in as signed_in
from .test_u4a_e2e import ui_world as ui_world
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]


def edit_button(page: Page) -> Locator:
    # a secret's is "Replace"
    return page.locator('#record-buttons [data-action="edit"]')


def edit(page: Page) -> None:
    edit_button(page).click()
    page.get_by_role("button", name="Discard changes").wait_for()
    page.wait_for_load_state("networkidle")
    page.evaluate("() => document.fonts.ready")


def discard(page: Page) -> None:
    page.get_by_role("button", name="Discard changes").click()
    edit_button(page).wait_for()
    page.wait_for_load_state("networkidle")


def only_typed(world: dict[str, Any]) -> list[str]:
    """One record of each form with a field whose value is never sent back."""
    server = MailServer.objects.create(name="Out", host="smtp.example.com", user="mailer")
    secret = vault.store(world["users"]["administrator"], "smtp.password", "s3cret", "For mail")
    hook = Channel.objects.create(name="Hook", kind="webhook", url="https://hooks.example.com/x")
    return [f"/mail-servers/{server.pk}", f"/secrets/{secret.pk}", f"/channels/{hook.pk}"]


def test_a_form_read_has_no_hole_and_edit_moves_nothing(signed_in, live_server, ui_world):
    page = signed_in
    faults = []
    for route in only_typed(ui_world):
        go(page, live_server, f"{route}?view=form")
        rows = [found for found in measure(page, []) if found[0] == "row"]
        faults += [f"{route}: {element}: {text}" for _, element, text in rows]
        read = places(page)
        edit(page)
        if places(page) != read:
            faults.append(f"{route}: Edit moved {set(read) ^ set(places(page))}")
        discard(page)
        if places(page) != read:
            faults.append(f"{route}: Discard moved {set(read) ^ set(places(page))}")
    assert not faults, "\n".join(faults)


def settled_places(page: Page) -> Any:
    """Where all stands once it stands still: the messages card fills after the tab is there."""
    page.wait_for_load_state("networkidle")
    found = places(page)
    for _ in range(20):
        page.wait_for_timeout(500)
        found, before = places(page), found
        if found == before:
            break
    return found


def stays(page: Page, read: Any, what: str, faults: list[str]) -> None:
    now = settled_places(page)
    if now != read:
        faults.append(f"{what} moved: read {set(read) - set(now)}, now {set(now) - set(read)}")


@pytest.mark.parametrize("width", (1440, 375))
def test_save_and_every_tab_move_nothing(signed_in, live_server, ui_world, width):
    page = signed_in
    prod = ui_world["prod"]
    person = ui_world["users"]["developer"]
    person.first_name = "Maximiliana Alexandrina Theodora"
    person.last_name = "Al-Harthy Abdulrahman Castellanos"
    person.save()
    secret = only_typed(ui_world)[1]
    faults: list[str] = []
    for route in (
        f"/projects/{prod.project_id}",
        f"/environments/{prod.pk}",
        f"/access/{person.pk}",
        secret,
    ):
        go(page, live_server, f"{route}?view=form", width)
        read = settled_places(page)
        edit(page)
        stays(page, read, f"{route}: Edit", faults)
        if route == secret:
            # a secret is replaced whole: its value goes along
            page.get_by_label("Value", exact=True).fill("another")
            box = page.get_by_label("Description", exact=True)
        else:
            box = page.locator("main article :is(textarea, input[type=text]):visible").first
        box.fill(box.input_value()[:-1] + "q")
        page.get_by_role("button", name="Save changes").click()
        edit_button(page).wait_for()
        stays(page, read, f"{route}: Save", faults)
    go(page, live_server, f"/environments/{prod.pk}?view=form", width)
    tabs = page.locator("main article [role=tab]")
    assert tabs.count() > 1
    for index in range(tabs.count()):
        tabs.nth(index).click()
        page.wait_for_load_state("networkidle")
        name = tabs.nth(index).inner_text()
        read = settled_places(page)
        edit(page)
        stays(page, read, f"tab {name}: Edit", faults)
        discard(page)
        stays(page, read, f"tab {name}: Discard", faults)
    assert not faults, "\n".join(faults)
