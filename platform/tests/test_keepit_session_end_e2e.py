"""When a session ends by itself the page goes to sign-in at once and without a question, whatever
is shown or half written (decision 0123)."""

import re
from collections.abc import Callable
from typing import Any

import pytest
from playwright.sync_api import Page, expect

from base.accounts import session_timeout
from base.tests.outbox_helpers import committed

from .test_chatter_e2e import world as world
from .test_keepit_e2e import ANSWER, ONCE, visit
from .test_keepit_round3_e2e import link_window
from .test_u4a_e2e import ui_world as ui_world
from .test_u5c2d_e2e import pass_time as pass_time
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]
IDLE_SECONDS = 600


@pytest.fixture(autouse=True)
def limits(settings):
    settings.SHISO_SESSION_LIMITS_SECONDS = (IDLE_SECONDS, 36_000)


def link_shown(page: Page, server: Any, request: Any) -> None:
    link_window(page, server, request.getfixturevalue("ui_world"))


def token_shown(page: Page, server: Any, request: Any) -> None:
    start, make, label, _copy, _what = ONCE["token"]
    dialog = start(page, server, request.getfixturevalue("ui_world"), 1440)
    dialog.get_by_role("button", name=make, exact=True).click()
    expect(dialog.get_by_role("textbox", name=label, exact=True)).to_be_visible(timeout=ANSWER)


def message_half_written(page: Page, server: Any, request: Any) -> None:
    world = request.getfixturevalue("world")
    visit(page, server, world.admin, f"/clients/{world.a.client.pk}", 1440)
    page.get_by_role("button", name="Send message", exact=True).click()
    page.get_by_role("textbox", name="Message", exact=True).fill("half written")


def form_changed(page: Page, server: Any, request: Any) -> None:
    world = request.getfixturevalue("world")
    visit(page, server, world.admin, f"/clients/{world.a.client.pk}", 1440)
    page.get_by_role("button", name="Edit", exact=True).click()
    page.get_by_role("textbox", name="Name", exact=True).fill("Not saved")


@pytest.mark.parametrize("end", ["idle limit", "session_expired"])
@pytest.mark.parametrize("shown", [link_shown, token_shown, message_half_written, form_changed])
def test_an_ended_session_leaves_without_a_question(
    page: Any,
    live_server: Any,
    request: Any,
    pass_time: Callable[[int], None],
    monkeypatch: Any,
    shown: Callable[..., None],
    end: str,
) -> None:
    shown(page, live_server, request)
    asked: list[str] = []

    def refuse(dialog: Any) -> None:
        asked.append(dialog.type)
        dialog.dismiss()

    page.on("dialog", refuse)
    if end == "idle limit":
        pass_time(IDLE_SECONDS + 1)
    else:
        # only the server's clock is past the limit: the next activity ping is refused
        later = session_timeout.now() + IDLE_SECONDS + 1
        monkeypatch.setattr(session_timeout, "now", lambda: later)
        page.clock.fast_forward(61_000)
        page.keyboard.press("Shift")
    expect(page).to_have_url(re.compile(r"/accounts/login/\?next="), timeout=ANSWER)
    assert not asked
