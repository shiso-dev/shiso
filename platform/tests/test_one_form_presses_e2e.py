"""The second press of a double click never reaches the button that took the pressed one's place."""

from typing import Any

import pytest
from django.utils import timezone
from playwright.sync_api import Locator, Page, Request

from base.accounts.models import User
from base.mail_server.models import MailServer
from base.tests.outbox_helpers import committed
from base.view_engine.registry import declarations
from fleet.agents.models import Host
from source.models import Repository

from .test_one_form_review_e2e import edit, go
from .test_one_form_review_e2e import signed_in as signed_in
from .test_u4a_e2e import ui_world as ui_world
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]

HEAD = "#record-buttons button"
READS = ("GET", "HEAD", "OPTIONS")


def centre(button: Locator) -> tuple[float, float]:
    box = button.bounding_box()
    assert box
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


def second_press(page: Page, at: tuple[float, float]) -> None:
    """The second press of a double click, at the same place, once the first has done its work."""
    page.mouse.move(*at)
    page.mouse.down(click_count=2)
    page.mouse.up(click_count=2)
    page.wait_for_timeout(800)
    page.wait_for_load_state("networkidle")


def named(page: Page, name: str) -> Locator:
    return page.get_by_role("button", name=name, exact=True)


def test_a_double_click_on_discard_does_nothing_more(signed_in, live_server, ui_world):
    page = signed_in
    # records whose head has a button beside Edit, where the made-up world has none
    MailServer.objects.create(name="Out", host="smtp.example.com")
    admin = ui_world["users"]["administrator"]
    Host.objects.create(name="h1", created_by=admin, state="enrolled")
    Repository.objects.create(
        project=ui_world["prod"].project, address="git@git.example.com:acme/erp.git",
        host="git.example.com", path="acme/erp", state="works",
        checked_at=timezone.now(), reached_at=timezone.now(),
    )  # fmt: skip
    invited = User.objects.create_user(username="no-password-yet", password=None)
    writes: list[str] = []

    def note(request: Request) -> None:
        if request.method not in READS:
            writes.append(f"{request.method} {request.url}")

    page.on("request", note)
    # nothing really runs: whatever is not a read is refused here
    page.route(
        "**/api/**",
        lambda route: route.fallback() if route.request.method in READS else route.abort(),
    )
    faults, seen, skipped = [], set(), {}
    for declaration in declarations().values():
        found = page.request.get(live_server.url + declaration.endpoint).json()["results"]
        model = declaration.model.lower()
        if not found:
            skipped[model] = "no record"
            continue
        pk = invited.pk if model == "accounts.user" else found[0]["id"]
        go(page, live_server, f"{declaration.route}/{pk}?view=form")
        edits, buttons = named(page, "Edit").count(), page.locator(HEAD).all_inner_texts()
        if edits != 1 or len(buttons) < 2 or not named(page, "Edit").is_enabled():
            skipped[model] = f"{edits} Edit, head {buttons}"
            continue
        seen.add(model)
        edit(page)
        at = centre(named(page, "Discard changes"))
        url, writes[:] = page.url, []
        page.mouse.click(*at)
        named(page, "Edit").wait_for()
        second_press(page, at)
        windows = page.get_by_role("dialog").count()
        if writes or windows or page.url != url:
            faults.append(f"{model}: {writes} windows={windows} at {page.url}")
    assert {"agents.host", "mail_server.mailserver"} <= seen, f"seen {seen}, skipped {skipped}"
    assert not faults, "\n".join(faults)


def test_a_double_click_on_save_stays_in_reading(signed_in, live_server, ui_world):
    page = signed_in
    go(page, live_server, f"/clients/{ui_world['prod'].client_id}")
    edit(page)
    page.locator("main article textarea").first.fill("Renamed Client")
    at = centre(named(page, "Save changes"))
    page.mouse.click(*at)
    named(page, "Edit").wait_for()
    second_press(page, at)
    assert named(page, "Discard changes").count() == 0


def test_a_double_click_on_edit_stays_in_edit_and_keys_still_press(
    signed_in, live_server, ui_world
):
    page = signed_in
    go(page, live_server, f"/clients/{ui_world['prod'].client_id}")
    at = centre(named(page, "Edit"))
    page.mouse.dblclick(*at)
    named(page, "Discard changes").wait_for()
    second_press(page, at)
    assert named(page, "Discard changes").count() == 1
    named(page, "Discard changes").press("Enter")
    named(page, "Edit").wait_for()
    named(page, "Edit").press("Space")
    named(page, "Discard changes").wait_for()
