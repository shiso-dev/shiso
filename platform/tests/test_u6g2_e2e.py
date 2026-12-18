"""U6g2 in the built browser app: the list of trusted browsers on Security and on the Two-step
sign-in page (decision 0138)."""

from datetime import timedelta
from pathlib import Path

import pytest
from django.utils import timezone
from playwright.sync_api import expect

from base.accounts.models import TrustedBrowser, hash_token
from base.tests.outbox_helpers import committed

from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled
from .test_u6a_e2e import sign_in
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]
OUT = Path(__file__).resolve().parents[2] / ".tmp/u6g2"
COOKIE = "shiso_trusted_browser"


@pytest.fixture
def browsers(page, live_server, ui_world):
    """Two trusted browsers of the administrator; the page's own browser is the first."""
    admin = ui_world["users"]["administrator"]
    soon = timezone.now() + timedelta(days=30)
    for token, label, used in (
        ("this-browser", "Chrome on Windows", timedelta(hours=1)),
        ("other-browser", "Safari on iPhone", timedelta(days=4)),
    ):
        TrustedBrowser.objects.create(
            user=admin,
            token_hash=hash_token(token),
            label=label,
            last_used_at=timezone.now() - used,
            expires_at=soon,
        )
    sign_in(page, live_server, ui_world)
    page.context.add_cookies([{"name": COOKIE, "value": "this-browser", "url": live_server.url}])


def test_security_lists_browsers_and_forgets_one(page, live_server, browsers):
    OUT.mkdir(exist_ok=True)
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(f"{live_server.url}/security")
    settled(page)
    expect(page.locator("td", has_text="Safari on iPhone")).to_be_visible()
    expect(page.get_by_text("This browser", exact=True).first).to_be_visible()
    page.screenshot(path=str(OUT / "security-1280.png"), full_page=True)
    page.get_by_role("button", name="Forget Safari on iPhone").click()
    expect(page.locator("td", has_text="Safari on iPhone")).to_have_count(0)
    expect(page.locator("td", has_text="Chrome on Windows")).to_be_visible()
    assert list(TrustedBrowser.objects.values_list("label", flat=True)) == ["Chrome on Windows"]


def test_two_step_page_lists_the_same_browsers(page, live_server, browsers):
    OUT.mkdir(exist_ok=True)
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(f"{live_server.url}/accounts/2fa/")
    expect(page.locator("li", has_text="Safari on iPhone")).to_be_visible()
    page.screenshot(path=str(OUT / "two-step-1280.png"), full_page=True)
    page.get_by_role("button", name="Forget", exact=True).last.click()
    page.wait_for_url("**/accounts/2fa/")
    assert TrustedBrowser.objects.count() == 1
