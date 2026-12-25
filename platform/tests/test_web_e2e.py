"""U2 browser journeys: real allauth views, committed data and the built Django shell."""

import json
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from django.core.signals import request_finished, request_started
from django.db import connections
from playwright.sync_api import Page, expect, sync_playwright

from base.accounts import services
from base.accounts.models import Grant, Role, User
from base.tenancy.models import Client
from base.tests.invitations_grants_helpers import make_admin, require_mfa_for
from base.tests.m02_world import ensure_roles
from base.tests.mfa_helpers import clock, code_at
from base.tests.outbox_helpers import committed
from base.tests.setup_admin_helpers import GOOD_PASSWORD as PASSWORD

pytestmark = [pytest.mark.e2e, committed]
ROOT = Path(__file__).resolve().parents[2]
ARTIFACTS = ROOT / ".tmp/u2"


class RequestsInFlight:
    """Counts requests the app is handling (Django's request signals fire in the live-server
    threads), so teardown can wait for them before the database flush takes its table locks."""

    def __init__(self) -> None:
        self.count = 0
        self.lock = threading.Lock()

    def _add(self, step: int) -> None:
        with self.lock:
            self.count += step

    def _started(self, **_: object) -> None:
        self._add(1)

    def _finished(self, **_: object) -> None:
        self._add(-1)

    def __enter__(self) -> "RequestsInFlight":
        request_started.connect(self._started, weak=False)
        request_finished.connect(self._finished, weak=False)
        return self

    def __exit__(self, *_: object) -> None:
        request_started.disconnect(self._started)
        request_finished.disconnect(self._finished)

    def wait_idle(self, timeout: float = 5.0) -> None:
        end = time.monotonic() + timeout
        while self.count > 0:
            assert time.monotonic() < end, f"{self.count} request(s) still being handled"
            time.sleep(0.02)


def load_after_layers(page: Page) -> Page:
    """`goto` and `reload` of this page first wait until a closed menu or dialog has taken its spare
    history entry back (web/src/lib/back-layers.ts): that step back cancels a load that has begun.
    A layer that is still open keeps its entry, so there is nothing to wait for."""

    def after_layers(load: Callable[..., Any]) -> Callable[..., Any]:
        def run(*args: Any, **kwargs: Any) -> Any:
            page.wait_for_function("""() => !history.state?.__layer || document.querySelector(
              '[role=dialog], [role=alertdialog], [role=menu], [role=listbox]')""")
            return load(*args, **kwargs)

        return run

    for name in ("goto", "reload"):
        setattr(page, name, after_layers(getattr(page, name)))
    return page


@pytest.fixture
def page() -> Iterator[Page]:
    # Keep Playwright's event loop inside each marked test, including database cleanup.
    with sync_playwright() as runtime, RequestsInFlight() as flight:
        ARTIFACTS.mkdir(parents=True, exist_ok=True)
        browser = runtime.chromium.launch()
        try:
            yield load_after_layers(browser.new_page(viewport={"width": 1280, "height": 900}))
        finally:
            browser.close()
            # a request the closed browser abandoned must end before the flush truncates tables
            flight.wait_idle()
            connections.close_all()


def no_overflow(page: Page, width: int) -> None:
    page.set_viewport_size({"width": width, "height": 900})
    page.wait_for_function("() => document.documentElement.scrollWidth <= window.innerWidth")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def axe(page: Page) -> None:
    page.evaluate((ROOT / "web/node_modules/axe-core/axe.min.js").read_text() + "; undefined")
    # Contrast read mid fade-in is a false failure: let short animations end first. Skip long ones
    # (the toast's 6 s countdown): waiting for them outlasts the toast and removes it.
    page.evaluate("""() => Promise.all(document.getAnimations()
      .filter(a => a.effect?.getComputedTiming().endTime < 1500)
      .map(a => a.finished.catch(() => null)))""")
    violations = page.evaluate("""async () => (await axe.run(document, {
      runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21aa', 'wcag22aa'] }
    })).violations.map(v => ({ id: v.id, impact: v.impact, nodes: v.nodes.map(n => n.target) }))""")
    assert violations == []


def sign_out(page: Page) -> None:
    # A shell request still running when the logout lands gets 403 once the session is gone, and
    # Chromium logs it as a console error; the person is already leaving, so only the test waits.
    page.wait_for_load_state("networkidle")
    page.get_by_role("button", name="Account menu", exact=True).click()
    page.get_by_role("menuitem", name="Sign out", exact=True).click()
    expect(page.get_by_role("heading", name="Sign in to SHISO")).to_be_visible()


def test_invited_developer_sets_password_enrols_and_signs_in_with_fresh_totp(
    page: Page, live_server
):
    require_mfa_for("administrator", "developer")
    ensure_roles()
    inviter = make_admin(f"inviter-{uuid.uuid4().hex[:8]}")
    username = f"invited-{uuid.uuid4().hex[:8]}"
    user, raw = services.create_invitation(inviter, f"{username}@example.com", username)
    client = Client.objects.create(name="Browser client", slug=f"browser-{uuid.uuid4().hex[:8]}")
    services.create_grant(inviter, user, Role.objects.get(key="developer"), client)
    errors: list[str] = []
    page.on(
        "pageerror",
        lambda error: (
            errors.append(str(error))
            if "ViewTransition opt-in disabled" not in str(error)
            else None
        ),
    )
    # Chromium reports the expected opt-out when an auth transition reaches the SPA.
    page.on(
        "console",
        lambda message: (
            errors.append(message.text)
            if message.type == "error" and "ViewTransition opt-in disabled" not in message.text
            else None
        ),
    )
    page.goto(f"{live_server.url}/invite/{raw}")
    expect(page.get_by_role("heading", name="Set your password")).to_be_visible()
    for width in (320, 640, 1280):
        no_overflow(page, width)
    axe(page)
    page.locator('[name="new_password1"]').fill(PASSWORD)
    page.locator('[name="new_password2"]').fill(PASSWORD)
    page.get_by_role("button", name="Set password", exact=True).click()
    expect(page.get_by_role("heading", name="Account ready")).to_be_visible()
    page.get_by_role("link", name="Open SHISO", exact=True).click()
    expect(page.get_by_role("heading", name="Sign in to SHISO")).to_be_visible()
    page.locator('[name="login"]').fill(username)
    page.locator('[name="password"]').fill(PASSWORD)
    page.get_by_role("button", name="Sign in", exact=True).click()
    expect(page.get_by_role("heading", name="Confirm your password")).to_be_visible()
    page.locator('[name="password"]').fill(PASSWORD)
    page.get_by_role("button", name="Confirm password").click()
    expect(page.get_by_role("heading", name="Set up two-step sign-in")).to_be_visible()
    qr_source = page.locator(".qr-code").get_attribute("src")
    assert qr_source and qr_source.startswith("data:image/svg+xml")
    page.get_by_text("Enter a setup key instead", exact=True).click()
    secret = page.locator(".secret").inner_text()
    no_overflow(page, 320)
    axe(page)
    with clock():
        page.locator('[name="code"]').fill(code_at(secret))
        page.get_by_role("button", name="Activate two-step sign-in").click()
        expect(page.get_by_role("heading", name="Save your recovery codes")).to_be_visible()
    expect(page.locator("#recovery_codes")).not_to_have_value("")
    axe(page)
    page.get_by_role("link", name="Open SHISO", exact=True).click()
    expect(page.get_by_role("heading", name="Attention", exact=True)).to_be_visible()
    sign_out(page)
    page.locator('[name="login"]').fill(username)
    page.locator('[name="password"]').fill(PASSWORD)
    page.get_by_role("button", name="Sign in", exact=True).click()
    expect(page.get_by_role("heading", name="Enter your code")).to_be_visible()
    with clock(1):
        page.locator('[name="code"]').fill(code_at(secret, 1))
        page.get_by_role("button", name="Verify code").click()
        expect(page.get_by_role("heading", name="Attention", exact=True)).to_be_visible()
    no_overflow(page, 1280)
    assert page.get_by_role("link", name="Hosts", exact=True).count() == 0
    assert page.get_by_role("link", name="People and access", exact=True).count() == 0
    # Attention is in no app: its menus are reached through the home menu
    page.get_by_role("link", name="SHISO: All apps", exact=True).click()
    page.get_by_role("navigation", name="Apps").get_by_role("link", name="Projects").click()
    expect(page.get_by_role("link", name="Projects", exact=True)).to_be_visible()
    page.evaluate("window.shellIdentity = 'same-document'")
    page.get_by_role("link", name="Projects", exact=True).click()
    expect(page.get_by_role("heading", name="Projects", exact=True)).to_be_visible()
    assert page.evaluate("window.shellIdentity") == "same-document"
    page.keyboard.press("Control+k")
    expect(page.locator("#global-search")).to_be_focused()
    axe(page)
    page.screenshot(path=str(ARTIFACTS / "shell-desktop.png"), full_page=True)
    for width in (1024, 640):
        no_overflow(page, width)
    page.keyboard.press("Escape")
    switcher = page.get_by_role("button", name="Projects: switch app", exact=True)
    switcher.click()
    menu = page.get_by_role("menu", name="Projects: switch app", exact=True)
    expect(menu.get_by_role("menuitem", name="Projects", exact=True)).to_be_visible()
    page.keyboard.press("Escape")
    expect(menu).to_have_count(0)
    expect(switcher).to_be_focused()
    assert not errors, json.dumps(errors)
    user.refresh_from_db()
    assert user.is_active


def test_administrator_without_mfa_can_only_enrol_and_sign_in_pages_reflow(page: Page, live_server):
    ensure_roles()
    username = f"pending-{uuid.uuid4().hex[:8]}"
    user = User.objects.create_user(username, f"{username}@example.com", PASSWORD)
    Grant.objects.create(user=user, role=Role.objects.get(key="administrator"))
    page.goto(f"{live_server.url}/accounts/login/")
    for width in (320, 640, 1024, 1280):
        no_overflow(page, width)
    no_overflow(page, 320)
    axe(page)
    page.screenshot(path=str(ARTIFACTS / "login-mobile.png"), full_page=True)
    page.locator('[name="login"]').fill(username)
    page.locator('[name="password"]').fill(PASSWORD)
    page.get_by_role("button", name="Sign in", exact=True).click()
    for path in ("/", "/environments/12", "/no/such/page"):
        page.goto(f"{live_server.url}{path}")
        assert "/accounts/reauthenticate/" in page.url or "/accounts/2fa/totp/activate/" in page.url
        assert page.get_by_role("navigation", name="Main menu").count() == 0
    assert not services.is_administrator(user)
