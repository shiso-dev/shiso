"""The drawn wordmark renders in the top bar and on sign-in, at its 24px minimum even at 320px."""

from pathlib import Path

import pytest
from playwright.sync_api import Page

from base.tests.outbox_helpers import committed

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import browser_errors as browser_errors
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled, viewport_bounds
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]
ROOT = Path(__file__).resolve().parents[2] / ".tmp/brand"


def wordmark_height(page: Page, selector: str) -> float:
    image = page.locator(selector)
    assert image.evaluate("i => i.complete && i.naturalWidth > 0"), "wordmark did not load"
    box = image.bounding_box()
    assert box
    return float(box["height"])


@pytest.mark.parametrize("width", [1280, 320])
def test_top_bar_wordmark(page, live_server, ui_world, width):
    ROOT.mkdir(parents=True, exist_ok=True)
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.set_viewport_size({"width": width, "height": 700})
    page.goto(live_server.url + "/projects")
    settled(page)
    home = page.get_by_role("link", name="SHISO: All apps", exact=True)
    assert home.is_visible() and home.get_attribute("href") == "/home"
    assert wordmark_height(page, "header img[src='/shiso-wordmark.svg']") == 24
    viewport_bounds(page, width)
    assert page.evaluate("fetch('/favicon.svg').then(r => r.ok)")
    page.screenshot(path=str(ROOT / f"top-bar-{width}.png"))


def test_sign_in_wordmark_and_powered_by(page, live_server):
    page.goto(live_server.url + "/accounts/login/")
    # Design B ships a light and a dark wordmark (decision 0130); CSS shows one, so the other is
    # display:none and out of the accessibility tree too.
    assert page.locator(".auth-brand img").count() == 2
    assert wordmark_height(page, ".auth-brand img:visible") == 32
    assert page.get_by_text("Powered by SHISO").is_visible()
    page.screenshot(path=str(ROOT / "sign-in-1280.png"))
