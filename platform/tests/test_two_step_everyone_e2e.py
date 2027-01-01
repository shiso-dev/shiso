"""TS2 rule 7: an invited person without a role gets from the link to SHISO without a dead end:
password, sign-in, set-up of two-step, recovery codes, SHISO."""

import re
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Page, expect

from base.accounts import services
from base.tests.invitations_grants_helpers import make_admin, require_mfa_for
from base.tests.m02_world import ensure_roles
from base.tests.mfa_flow_helpers import make_user
from base.tests.mfa_helpers import clock, code_at
from base.tests.outbox_helpers import committed
from base.tests.setup_admin_helpers import GOOD_PASSWORD as PASSWORD

from .test_u4a_e2e import authenticate
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]
SHOTS = Path(__file__).resolve().parents[2] / ".tmp/ts2-shots"


@pytest.mark.parametrize("size", [(1440, 900), (375, 812)])
def test_an_invited_person_without_a_role_gets_in(page: Page, live_server: Any, size):
    ensure_roles()
    _, raw = services.create_invitation(make_admin(), "new@example.com", "newcomer")
    page.set_viewport_size({"width": size[0], "height": size[1]})
    SHOTS.mkdir(parents=True, exist_ok=True)

    page.goto(f"{live_server.url}/invite/{raw}")
    for name in ("new_password1", "new_password2"):
        page.locator(f'[name="{name}"]').fill(PASSWORD)
    page.locator('form button[type="submit"]').click()
    page.goto(f"{live_server.url}/accounts/login/")
    page.locator('[name="login"]').fill("newcomer")
    page.locator('[name="password"]').fill(PASSWORD)
    page.locator('form button[type="submit"]').click()

    confirm = page.get_by_role("button", name="Confirm password", exact=True)
    title = page.get_by_role("heading", name="Set up two-step sign-in")
    expect(confirm.or_(title)).to_be_visible()
    if confirm.is_visible():
        page.locator('[name="password"]').fill(PASSWORD)
        confirm.click()
    expect(title).to_be_visible()
    expect(page.locator("body")).to_contain_text("SHISO asks everyone for two-step sign-in.")
    expect(page.locator('a[href="/preferences"]')).to_have_count(0)
    expect(page.get_by_role("button", name="Sign out")).to_be_visible()
    page.screenshot(path=str(SHOTS / f"set-up-{size[0]}.png"), full_page=True)

    page.get_by_text("Enter a setup key instead").click()
    secret = page.locator(".secret").inner_text().strip()
    with clock():
        page.locator('[name="code"]').fill(code_at(secret))
        page.get_by_role("button", name="Activate two-step sign-in").click()
        expect(page.get_by_role("heading", name="Save your recovery codes")).to_be_visible()
    page.get_by_role("link", name="Open SHISO").click()
    expect(page).to_have_url(re.compile(rf"^{re.escape(live_server.url)}/(?!accounts)"))
    expect(page.get_by_role("main")).to_be_visible()
    page.screenshot(path=str(SHOTS / f"shiso-{size[0]}.png"), full_page=True)


def sign_in(page: Page, username: str) -> None:
    page.locator('[name="login"]').fill(username)
    page.locator('[name="password"]').fill(PASSWORD)
    page.locator('form button[type="submit"]').click()


def activate(page: Page, secret: str) -> None:
    page.locator('[name="code"]').fill(code_at(secret))
    page.get_by_role("button", name="Activate two-step sign-in").click()


def test_a_dark_first_set_up_keeps_the_wanted_page_and_survives_back(page: Page, live_server: Any):
    ensure_roles()
    make_user("dev", "developer")
    page.context.add_cookies([{"name": "shiso_theme", "value": "dark", "url": live_server.url}])
    wanted = f"{live_server.url}/preferences"

    page.goto(wanted)
    sign_in(page, "dev")
    expect(page.get_by_role("heading", name="Set up two-step sign-in")).to_be_visible()
    expect(page.locator(".qr-code")).to_have_css("background-color", "rgb(255, 255, 255)")
    expect(page.locator(".qr-code")).to_have_css("border-top-color", "rgb(255, 255, 255)")
    page.get_by_text("Enter a setup key instead").click()
    secret = page.locator(".secret").inner_text().strip()
    with clock():
        page.locator('[name="code"]').fill("000000" if code_at(secret) != "000000" else "111111")
        page.get_by_role("button", name="Activate two-step sign-in").click()
        expect(page.get_by_text("Incorrect code.")).to_be_visible()
        activate(page, secret)
        expect(page.get_by_role("heading", name="Save your recovery codes")).to_be_visible()
    expect(page.get_by_role("link", name="Open SHISO")).to_have_attribute("href", "/preferences")

    page.go_back()  # no browser error page, and no "cannot be turned off"
    expect(page).to_have_url(wanted)
    expect(page.locator("main").get_by_role("tab", name="Security", exact=True)).to_be_visible()

    page.goto(f"{live_server.url}/accounts/2fa/totp/deactivate/", referer=wanted)
    expect(page.locator("body")).to_contain_text("SHISO asks everyone for two-step sign-in, so it")
    expect(page.locator("body")).not_to_contain_text("Your role requires it")
    page.get_by_role("link", name="Back", exact=True).click()
    expect(page).to_have_url(wanted)


def test_a_click_in_an_open_page_opens_there_after_set_up_and_an_ended_session_signs_in(
    page: Page, live_server: Any
):
    ensure_roles()
    require_mfa_for("administrator")
    user = make_user("dev", "developer")
    authenticate(page, live_server, user)
    page.goto(f"{live_server.url}/preferences#tab=security")
    expect(page.get_by_role("heading", name="Two-step sign-in")).to_be_visible()

    require_mfa_for("everyone")
    page.get_by_role("link", name="SHISO: All apps", exact=True).click()
    page.get_by_role("navigation", name="Apps").get_by_role("link", name="Projects").click()
    page.wait_for_url("**/accounts/reauthenticate/**")  # this session never gave the password
    page.locator('[name="password"]').fill(PASSWORD)
    page.get_by_role("button", name="Confirm password", exact=True).click()
    page.get_by_text("Enter a setup key instead").click()
    secret = page.locator(".secret").inner_text().strip()
    with clock():
        activate(page, secret)
        page.get_by_role("link", name="Open SHISO").click()
    expect(page).to_have_url(re.compile(r"/projects"))
    expect(page.get_by_role("main")).to_be_visible()
    wanted = page.url

    # A page at rest: a read still on its way would meet the ended session first and leave by
    # itself (that way out is proven in test_keepit_session_end_e2e), and the click not be asked.
    page.goto(f"{live_server.url}/home", wait_until="networkidle")
    services.end_sessions(user)  # set up or reset in another browser
    page.get_by_role("navigation", name="Apps").get_by_role("link", name="Projects").click()
    expect(page.get_by_role("heading", name="Sign in to SHISO")).to_be_visible()
    assert "next=%2Fprojects" in page.url, (page.url, wanted)
