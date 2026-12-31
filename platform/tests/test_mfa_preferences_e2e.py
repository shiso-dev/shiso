"""Two-step sign-in from Preferences in the built browser app: every action loads allauth's own
page as a new document, allauth still asks for the password, and the way leads back."""

from pathlib import Path
from typing import Any

import pytest
from allauth.mfa.models import Authenticator
from allauth.mfa.recovery_codes.internal.auth import RecoveryCodes
from playwright.sync_api import Page, expect

from base.accounts.models import User
from base.tests.invitations_grants_helpers import require_mfa_for
from base.tests.m02_world import ensure_roles
from base.tests.mfa_flow_helpers import make_user
from base.tests.mfa_helpers import add_totp
from base.tests.outbox_helpers import committed
from base.tests.setup_admin_helpers import GOOD_PASSWORD as PASSWORD

from .test_u4a_e2e import authenticate
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]
SHOTS = Path(__file__).resolve().parents[2] / ".tmp/mfa-shots"


def preferences(page: Page, live_server: Any, *, two_step: bool) -> User:
    """A developer (two-step not required) on Preferences, the SPA running."""
    ensure_roles()
    require_mfa_for("administrator")
    user = make_user("mfa-person", "developer")
    if two_step:
        add_totp(user)
        RecoveryCodes.activate(user)
    authenticate(page, live_server, user)
    page.goto(f"{live_server.url}/preferences#tab=security")
    expect(page.get_by_role("heading", name="Two-step sign-in")).to_be_visible()
    page.evaluate("window.sameDocument = true")
    return user


def confirm_password(page: Page) -> None:
    """allauth asks first; getting here must have been a new document, not an SPA move."""
    page.wait_for_url("**/accounts/reauthenticate/**")
    assert page.evaluate("window.sameDocument === undefined"), "the SPA router kept the link"
    page.locator('[name="password"]').fill(PASSWORD)
    page.get_by_role("button", name="Confirm password", exact=True).click()


def back_to_preferences(page: Page, live_server: Any) -> None:
    page.locator('a[href="/preferences#tab=security"]').click()
    expect(page).to_have_url(f"{live_server.url}/preferences#tab=security")
    expect(page.get_by_role("heading", name="Two-step sign-in")).to_be_visible()


def test_set_up_loads_allauths_page_and_leads_back(page, live_server):
    preferences(page, live_server, two_step=False)
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / "preferences-off.png"), full_page=True)
    page.get_by_role("link", name="Set up", exact=True).click()
    confirm_password(page)
    page.wait_for_url("**/accounts/2fa/totp/activate/**")
    expect(page.get_by_role("heading", name="Set up two-step sign-in")).to_be_visible()
    back_to_preferences(page, live_server)


def test_recovery_codes_ask_for_the_password_then_lead_back(page, live_server):
    user = preferences(page, live_server, two_step=True)
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / "preferences-on.png"), full_page=True)
    stored = Authenticator.objects.get(user=user, type=Authenticator.Type.RECOVERY_CODES)
    code = RecoveryCodes(stored).get_unused_codes()[0]
    page.get_by_role("link", name="Show recovery codes", exact=True).click()
    page.wait_for_url("**/accounts/reauthenticate/**")
    assert code not in page.content()
    confirm_password(page)
    page.wait_for_url("**/accounts/2fa/recovery-codes/**")
    expect(page.locator("body")).to_contain_text(code)
    back_to_preferences(page, live_server)


def test_turn_off_asks_for_the_password_and_ends_on_preferences(page, live_server):
    user = preferences(page, live_server, two_step=True)
    page.get_by_role("link", name="Turn off", exact=True).click()
    confirm_password(page)
    page.wait_for_url("**/accounts/2fa/totp/deactivate/**")
    page.get_by_role("button", name="Turn off two-step sign-in", exact=True).click()
    expect(page).to_have_url(f"{live_server.url}/preferences#tab=security")
    expect(page.get_by_role("link", name="Set up", exact=True)).to_be_visible()
    assert not Authenticator.objects.filter(user=user, type=Authenticator.Type.TOTP).exists()
