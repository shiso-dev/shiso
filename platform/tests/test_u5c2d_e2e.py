"""U5c2d in the built browser app: the sign-out warning, Stay signed in, expiry back to the same
page, activity that keeps a session alive, tabs that share it, and the Security settings tab.

The limits are the test's own (idle 10 minutes, so the warning opens 2 minutes before), and so is
the time: the server's and the browser's clocks jump together, and no step has to be quick."""

import re
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from base.accounts import session_timeout
from base.accounts.models import Grant, Role, User
from base.audit.models import AuditEvent
from base.configuration.values import settings_value
from base.tenancy.models import Client
from base.tests.mfa_helpers import add_totp, clock, code_at
from base.tests.outbox_helpers import committed
from base.tests.setup_admin_helpers import GOOD_PASSWORD

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled, ui_gates, viewport_bounds
from .test_web_e2e import axe
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]
ARTIFACTS = Path(__file__).resolve().parents[2] / ".tmp/u5c2d"
WIDTHS = [1280, 375]
IDLE_SECONDS = 600
BACKGROUND = {"X-SHISO-Background": "1"}  # checked for expiry, never counted as activity


@pytest.fixture(autouse=True)
def limits(settings):
    settings.SHISO_SESSION_LIMITS_SECONDS = (IDLE_SECONDS, 36_000)


@pytest.fixture
def pass_time(page, monkeypatch) -> Callable[[int], None]:
    """Both clocks jump by so many seconds, the server's first: the browser may ask it at once."""
    ahead = 0
    monkeypatch.setattr(session_timeout, "now", lambda: time.time() + ahead)
    page.clock.install()

    def jump(seconds: int) -> None:
        nonlocal ahead
        ahead += seconds
        page.clock.fast_forward(seconds * 1000)

    return jump


@pytest.fixture(autouse=True)
def browser_errors(page):
    errors: list[str] = []
    ignored = "ViewTransition opt-in disabled"

    def allowed(message) -> bool:
        # The Security test deliberately submits one value outside the bounds.
        refused = "status of 400" in message.text and message.location.get("url", "").endswith(
            "/api/v1/session-limits"
        )
        # At the idle limit the browser asks the server, which answers that the session has ended.
        ended = "status of 401" in message.text and message.location.get("url", "").endswith(
            "/api/v1/session/activity"
        )
        return ignored in message.text or refused or ended

    page.on("pageerror", lambda e: errors.append(str(e)) if ignored not in str(e) else None)
    page.on(
        "console",
        lambda m: errors.append(m.text) if m.type == "error" and not allowed(m) else None,
    )
    yield
    assert errors == []


@pytest.fixture
def person(ui_world) -> User:
    """A developer who can sign in with a password and, as everyone does, a two-step code."""
    user = User.objects.create_user("u5c2d-person", "person@example.com", GOOD_PASSWORD)
    Grant.objects.create(
        user=user,
        role=Role.objects.get(key="developer"),
        client=Client.objects.get(slug="u4a-acme"),
    )
    add_totp(user)
    return user


def capture(page: Page, name: str, width: int) -> None:
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(ARTIFACTS / f"{name}-{width}.png"), full_page=True)


def still_signed_in(page: Page, live_server) -> bool:
    """Without counting as activity: a background read is refused once the session has ended."""
    return page.request.get(live_server.url + "/api/v1/navigation?version=2", headers=BACKGROUND).ok


def warning(page: Page):
    return page.get_by_role("dialog", name="Signing out soon", exact=True)


def activity_recorded(page: Page):
    """The server has answered a report of activity: only then may its clock move on."""
    return page.expect_response(
        lambda r: r.url.endswith("/api/v1/session/activity") and r.request.method == "POST"
    )


@pytest.mark.parametrize("width", WIDTHS)
def test_warning_stay_signed_in_then_expiry_and_back_to_the_same_page(
    page, live_server, person, width, pass_time
):
    authenticate(page, live_server, person)
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"{live_server.url}/clients?view=list")
    settled(page)
    dialog = warning(page)
    pass_time(IDLE_SECONDS - 100)
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text("You'll be signed out in")
    expect(dialog).to_contain_text("because of inactivity.")
    stay = dialog.get_by_role("button", name="Stay signed in", exact=True)
    expect(stay).to_be_focused()
    expect(dialog.get_by_role("button", name="Sign out", exact=True)).to_be_visible()
    viewport_bounds(page, width)
    axe(page)
    failures: list[str] = []
    ui_gates(page, "sign-out warning", "/clients", width, failures)
    assert failures == []
    capture(page, "warning", width)
    with activity_recorded(page):
        stay.click()
    expect(dialog).to_be_hidden()
    # Past the original deadline the session still lives, and the clock started again.
    pass_time(IDLE_SECONDS - 100)
    expect(dialog).to_be_visible()
    assert still_signed_in(page, live_server)
    # Doing nothing ends at the sign-in page, with this route as next.
    pass_time(100)
    expect(page).to_have_url(re.compile(r"/accounts/login/\?next=%2Fclients%3Fview%3Dlist$"))
    expect(page.get_by_role("heading", name="Sign in to SHISO")).to_be_visible()
    assert AuditEvent.objects.filter(action="session.idle_expired", actor=person).exists()
    capture(page, "signed-out", width)
    page.locator('[name="login"]').fill(person.username)
    page.locator('[name="password"]').fill(GOOD_PASSWORD)
    page.get_by_role("button", name="Sign in", exact=True).click()
    with clock():
        page.locator('[name="code"]').fill(code_at(add_totp(person)))  # the secret they have
        page.get_by_role("button", name="Verify code").click()
        expect(page).to_have_url(f"{live_server.url}/clients?view=list")
    settled(page)


def test_typing_keeps_a_session_alive_past_the_idle_limit(page, live_server, person, pass_time):
    authenticate(page, live_server, person)
    page.goto(f"{live_server.url}/clients?view=list")
    settled(page)
    search = page.get_by_label("Search this list", exact=True)
    search.click()
    for _ in range(8):  # 800 s of typing, longer than the 600 s limit
        with activity_recorded(page):
            page.keyboard.type("a")
            pass_time(100)
    expect(warning(page)).to_have_count(0)
    assert still_signed_in(page, live_server)  # only the activity pings kept the server's clock


def test_activity_in_one_tab_keeps_every_tab_alive(page, live_server, person, pass_time):
    authenticate(page, live_server, person)
    page.goto(f"{live_server.url}/clients?view=list")
    with page.expect_popup() as popup:  # a tab in the same browser profile, so it shares storage
        page.evaluate("url => window.open(url)", f"{live_server.url}/projects?view=list")
    other = popup.value
    settled(page)
    settled(other)
    pass_time(IDLE_SECONDS - 100)
    expect(warning(page)).to_be_visible()
    expect(warning(other)).to_be_visible()
    warning(page).get_by_role("button", name="Stay signed in", exact=True).click()
    expect(warning(page)).to_be_hidden()
    expect(warning(other)).to_be_hidden()  # dismissed there too, without touching it
    other.close()


@pytest.mark.parametrize("width", [1280])
def test_security_tab_changes_both_limits(page, live_server, ui_world, settings, width):
    del settings.SHISO_SESSION_LIMITS_SECONDS  # the real limits, so this page does not time out
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"{live_server.url}/security")
    settled(page)
    expect(page.get_by_role("tab", name="Security", selected=True)).to_be_visible()
    idle = page.get_by_label("Sign out after inactivity (minutes)")
    longest = page.get_by_label("Longest sign-in (hours)")
    save = page.get_by_role("button", name="Save", exact=True)
    expect(idle).to_have_value("60")
    expect(longest).to_have_value("12")
    expect(save).to_be_disabled()
    viewport_bounds(page, width)
    axe(page)
    failures: list[str] = []
    ui_gates(page, "security", "/security", width, failures)
    assert failures == []
    capture(page, "security", width)
    idle.fill("0")
    save.click()
    expect(page.get_by_text("must be at least 1")).to_be_visible()
    assert settings_value("base.session_idle_minutes") == 60
    idle.fill("30")
    longest.fill("8")
    save.click()
    expect(page.get_by_text("Security settings saved.").first).to_be_visible()
    page.reload()
    expect(idle).to_have_value("30")
    expect(longest).to_have_value("8")

    assert (
        settings_value("base.session_idle_minutes"),
        settings_value("base.session_max_hours"),
    ) == (30, 8)
    assert AuditEvent.objects.filter(action="setting.changed").count() == 2
    axe(page)
