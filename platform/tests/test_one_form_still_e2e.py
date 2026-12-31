"""A form that holds what is only typed has no hole while it is read, and nothing on a record's
sheet moves on Edit, Save or Discard."""

from typing import Any

import pytest
from playwright.sync_api import Locator, Page

from base.vault import services as vault
from base.mail_server.models import MailServer
from base.tests.outbox_helpers import committed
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
        holes = [f"{route}: {found[1]}: {found[2]}" for found in measure(page, []) if found[0] == "row"]
        faults += holes
        read = places(page)
        edit(page)
        if places(page) != read:
            faults.append(f"{route}: Edit moved {set(read) ^ set(places(page))}")
        discard(page)
        if places(page) != read:
            faults.append(f"{route}: Discard moved {set(read) ^ set(places(page))}")
    assert not faults, "\n".join(faults)
