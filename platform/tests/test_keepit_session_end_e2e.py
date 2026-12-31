"""When a session ends by itself the page goes to sign-in at once and without a question, whatever
is shown or half written (decision 0123), and Back does not bring it back."""

import re
from collections.abc import Callable
from typing import Any

import pytest
from django.test import override_settings
from playwright.sync_api import Page, expect

from base.accounts import services, session_timeout
from base.accounts.models import User
from base.tests.outbox_helpers import committed
from mail import live

from .test_chatter_e2e import world as world
from .test_keepit_e2e import ANSWER, ONCE, visit
from .test_keepit_round3_e2e import link_window
from .test_u4a_e2e import ui_world as ui_world
from .test_u5c2d_e2e import pass_time as pass_time
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]
IDLE_SECONDS = 600
PASSWORD = "correct horse battery staple 42"


@pytest.fixture(autouse=True)
def limits(settings):
    settings.SHISO_SESSION_LIMITS_SECONDS = (IDLE_SECONDS, 36_000)


@pytest.fixture
def bus(monkeypatch):
    """The long poll as the async process serves it, asked again every half second."""
    monkeypatch.setattr(live, "POLL_SECONDS", 0.5)
    with override_settings(ROOT_URLCONF="tests.live_in_web_urls", SHISO_LIVE=True):
        yield
        live.wake(list(User.objects.values_list("pk", flat=True)))


def link_shown(page: Page, server: Any, request: Any) -> Any:
    ui_world = request.getfixturevalue("ui_world")
    link_window(page, server, ui_world)
    return ui_world["users"]["administrator"]


def token_shown(page: Page, server: Any, request: Any) -> Any:
    start, make, label, _copy, _what = ONCE["token"]
    ui_world = request.getfixturevalue("ui_world")
    dialog = start(page, server, ui_world, 1440)
    dialog.get_by_role("button", name=make, exact=True).click()
    expect(dialog.get_by_role("textbox", name=label, exact=True)).to_be_visible(timeout=ANSWER)
    return ui_world["users"]["administrator"]


def message_half_written(page: Page, server: Any, request: Any) -> Any:
    world = request.getfixturevalue("world")
    visit(page, server, world.admin, f"/clients/{world.a.client.pk}", 1440)
    page.get_by_role("button", name="Send message", exact=True).click()
    page.get_by_role("textbox", name="Message", exact=True).fill("half written")
    return world.admin


def form_changed(page: Page, server: Any, request: Any) -> Any:
    world = request.getfixturevalue("world")
    visit(page, server, world.admin, f"/clients/{world.a.client.pk}", 1440)
    page.get_by_role("button", name="Edit", exact=True).click()
    page.get_by_role("textbox", name="Name", exact=True).fill("Not saved")
    return world.admin


@pytest.mark.parametrize("end", ["idle limit", "session_expired", "signed out elsewhere"])
@pytest.mark.parametrize("shown", [link_shown, token_shown, message_half_written, form_changed])
def test_an_ended_session_leaves_without_a_question(
    page: Any,
    live_server: Any,
    request: Any,
    pass_time: Callable[[int], None],
    monkeypatch: Any,
    bus: None,
    shown: Callable[..., Any],
    end: str,
) -> None:
    person = shown(page, live_server, request)
    asked: list[str] = []

    def refuse(dialog: Any) -> None:
        asked.append(dialog.type)
        dialog.dismiss()

    page.on("dialog", refuse)
    if end == "idle limit":
        pass_time(IDLE_SECONDS + 1)
    elif end == "signed out elsewhere":
        services.end_sessions(person)  # the bus says so: no press, no clock
    else:
        # only the server's clock is past the limit: the next activity ping is refused
        later = session_timeout.now() + IDLE_SECONDS + 1
        monkeypatch.setattr(session_timeout, "now", lambda: later)
        page.clock.fast_forward(61_000)
        page.keyboard.press("Shift")
    expect(page).to_have_url(re.compile(r"/accounts/login/\?next="), timeout=ANSWER)
    assert not asked


def test_back_does_not_bring_the_link_back(
    page: Any, live_server: Any, request: Any, pass_time: Callable[[int], None]
) -> None:
    link_shown(page, live_server, request)
    pass_time(IDLE_SECONDS + 1)
    expect(page).to_have_url(re.compile(r"/accounts/login/\?next="), timeout=ANSWER)
    page.go_back()
    page.wait_for_load_state()
    expect(page.get_by_role("heading", name="Sign in to SHISO")).to_be_visible(timeout=ANSWER)
    expect(page.get_by_role("textbox", name="Link")).to_have_count(0)
    assert "/invite/" not in page.content()


def test_sign_out_pressed_here_lands_once_on_sign_in(
    page: Any, live_server: Any, request: Any, bus: None
) -> None:
    ui_world = request.getfixturevalue("ui_world")
    visit(page, live_server, ui_world["users"]["administrator"], "/projects", 1440)
    held: list[Any] = []
    # the server has ended the session, its answer is still on the way: the bus says 401 meanwhile
    page.route(
        "**/accounts/logout/",
        lambda route: held.append((route, route.fetch(max_redirects=0))),
    )
    landed: list[str] = []
    page.on(
        "request",
        lambda sent: landed.append(sent.url) if "/accounts/login/" in sent.url else None,
    )
    page.get_by_role("button", name="Account menu").click()
    try:
        # by the keyboard: a click waits for the navigation, and this test holds its answer back
        page.get_by_role("menuitem", name="Sign out").focus()
        page.keyboard.press("Enter")
        page.wait_for_timeout(3000)
        assert held and not landed
    finally:
        for route, answer in held:
            route.fulfill(response=answer)
    expect(page.get_by_role("heading", name="Sign in to SHISO")).to_be_visible(timeout=ANSWER)
    assert not any("next=" in url for url in landed)


def test_a_password_change_in_another_window_keeps_the_half_written_message(
    page: Any, live_server: Any, request: Any, bus: None, monkeypatch: Any
) -> None:
    world = request.getfixturevalue("world")
    world.admin.set_password(PASSWORD)
    world.admin.save(update_fields=["password"])
    monkeypatch.setattr(live, "POLL_SECONDS", 60.0)  # the poll is held while the password changes
    message_half_written(page, live_server, request)
    address = page.url
    page.wait_for_timeout(1500)
    # not in a second tab: a page at the back lets its poll go, and this one is to hold it
    change = f"{live_server.url}/accounts/password/change/"
    page.request.get(change)
    token = next(c["value"] for c in page.context.cookies() if c["name"] == "csrftoken")
    new = PASSWORD + " again"
    page.request.post(
        change,
        form={
            "csrfmiddlewaretoken": token,
            "oldpassword": PASSWORD,
            "password1": new,
            "password2": new,
        },
    )
    world.admin.refresh_from_db()
    assert world.admin.check_password(new)
    with page.expect_response(lambda answer: "/api/v1/bus" in answer.url) as ended:
        live.wake([world.admin.pk])  # the held poll looks with its old cookie
    assert ended.value.status == 401
    with page.expect_request(lambda sent: "/api/v1/bus" in sent.url):
        pass  # it goes on asking
    page.wait_for_timeout(2000)
    assert page.url == address
    expect(page.get_by_role("textbox", name="Message", exact=True)).to_have_value("half written")


def test_sign_out_in_the_warning_asks_no_second_question(
    page: Any, live_server: Any, request: Any, pass_time: Callable[[int], None]
) -> None:
    link_shown(page, live_server, request)
    asked: list[str] = []

    def refuse(dialog: Any) -> None:
        asked.append(dialog.type)
        dialog.dismiss()

    page.on("dialog", refuse)
    pass_time(IDLE_SECONDS - 100)
    warning = page.get_by_role("dialog", name="Signing out soon")
    expect(warning).to_contain_text("Unsaved changes will be lost.")
    warning.get_by_role("button", name="Sign out", exact=True).click()
    expect(page.get_by_role("heading", name="Sign in to SHISO")).to_be_visible(timeout=ANSWER)
    assert not asked
