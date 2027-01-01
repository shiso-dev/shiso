"""The account pages in a browser, and the card of a page that does not load."""

from typing import Any

import pytest

from base.accounts import services
from base.accounts.models import AccountToken, User
from base.tests.invitations_grants_helpers import make_user
from base.tests.m02_world import ensure_roles
from base.tests.outbox_helpers import committed
from base.tests.setup_admin_helpers import GOOD_PASSWORD

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_web_e2e import page as page  # noqa: F401

pytestmark = [pytest.mark.e2e, committed]
REAUTHENTICATE = "/accounts/reauthenticate/?next=/accounts/2fa/totp/deactivate/"
INPUTS = "main input:not([type=hidden]):not([type=checkbox])"

# A colour given by a token, as the browser computes it.
TOKEN = """name => { const probe = document.createElement('i');
  probe.style.color = `var(${name})`; document.body.append(probe);
  const colour = getComputedStyle(probe).color; probe.remove(); return colour }"""
# From the bottom of the message to the nearest thing below it.
GAP = """box => { const bottom = box.getBoundingClientRect().bottom;
  const tops = [...document.querySelectorAll('main *')]
    .filter(e => !box.contains(e) && !e.contains(box) && e.getClientRects().length)
    .map(e => e.getBoundingClientRect().top).filter(top => top >= bottom - 1);
  return Math.min(...tops) - bottom }"""
LOOK = """e => { const s = getComputedStyle(e);
  return [s.backgroundColor, s.color, s.paddingTop, s.paddingLeft, s.borderTopLeftRadius] }"""
# The first box round the element, inside the page, that has a ground of its own.
CARD = """e => { while (e && e.tagName !== 'MAIN') { const s = getComputedStyle(e);
    if (s.backgroundColor !== 'rgba(0, 0, 0, 0)')
      return [s.backgroundColor, s.boxShadow, s.borderTopLeftRadius];
    e = e.parentElement } return null }"""


@pytest.fixture(autouse=True)
def roles():
    ensure_roles()


def link(purpose: str) -> str:
    user = User.objects.create(username=f"new-{purpose}", is_active=False)
    return f"/{purpose}/{services.issue_token(user, AccountToken.Purpose(purpose))}"


def password_step(page: Any, live_server: Any, username: str, password: str) -> None:
    page.goto(live_server.url + "/accounts/login/")
    page.locator("input[name=login]").fill(username)
    page.locator("input[name=password]").fill(password)
    page.get_by_role("button", name="Sign in").click()


def at_rest(page: Any, where: str) -> None:
    page.mouse.move(0, 0)
    page.evaluate("document.activeElement.blur()")
    page.wait_for_timeout(400)  # the line's transition
    for scheme in ("light", "dark"):
        page.emulate_media(color_scheme=scheme)
        page.wait_for_timeout(400)
        wanted = page.evaluate(TOKEN, "--border-strong")
        fields = page.locator(INPUTS)
        assert fields.count(), where
        for field in fields.all():
            line = field.evaluate(
                "e => [getComputedStyle(e).borderBottomColor, "
                "parseFloat(getComputedStyle(e).borderBottomWidth)]"
            )
            assert line[0] == wanted and line[1] >= 1, (where, scheme, line)


def test_fields_are_seen_at_rest(page, live_server):
    page.goto(live_server.url + "/accounts/login/")
    at_rest(page, "sign-in")
    for purpose in ("invite", "setup"):
        page.goto(live_server.url + link(purpose))
        at_rest(page, purpose)
    user = make_user("resting")
    password_step(page, live_server, user.username, GOOD_PASSWORD)
    page.locator("input[name=code]").wait_for()  # the click returns before the next page is in
    at_rest(page, "code")
    page.context.clear_cookies()
    authenticate(page, live_server, user)
    page.goto(live_server.url + REAUTHENTICATE)
    at_rest(page, "confirm password")


def refusal(page: Any, where: str) -> list[str]:
    box = page.get_by_role("alert")
    box.wait_for()
    assert abs(box.evaluate(GAP) - 16) <= 1, (where, box.evaluate(GAP))
    for item in box.locator("li").all():
        assert item.evaluate("e => getComputedStyle(e).listStyleType") == "none", where
    look: list[str] = box.evaluate(LOOK)
    return look


def test_a_refusal_looks_the_same_and_stands_clear(page, live_server):
    user = make_user("refused")
    password_step(page, live_server, user.username, "not-the-password")
    sign_in = refusal(page, "sign-in")
    password_step(page, live_server, user.username, GOOD_PASSWORD)
    page.locator("input[name=code]").fill("000000")
    page.get_by_role("button", name="Verify code").click()
    code = refusal(page, "code")
    page.context.clear_cookies()
    authenticate(page, live_server, user)
    page.goto(live_server.url + REAUTHENTICATE)
    page.locator("input[name=password]").fill("not-the-password")
    page.get_by_role("button", name="Confirm password").click()
    confirm = refusal(page, "confirm password")
    assert sign_in == code == confirm


@pytest.mark.parametrize("width", [1440, 375])
def test_the_tick_box_stands_before_its_words(page, live_server, width):
    user = make_user("ticking")
    page.set_viewport_size({"width": width, "height": 800})
    password_step(page, live_server, user.username, GOOD_PASSWORD)
    tick = page.get_by_role("checkbox", name="Trust this browser")
    box = tick.bounding_box()
    words = page.get_by_text("Trust this browser", exact=True).bounding_box()
    field = page.locator("input[name=code]").bounding_box()
    assert box and words and field
    assert 0 <= words["x"] - (box["x"] + box["width"]) <= 16, (box, words)
    assert abs((box["y"] + box["height"] / 2) - (words["y"] + words["height"] / 2)) <= 4
    assert box["x"] >= field["x"] - 1
    assert box["x"] + box["width"] <= field["x"] + field["width"] + 0.5


def test_a_page_that_does_not_load_stands_in_the_card_of_not_found(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(live_server.url + "/projects/999999")
    missing = page.locator("main").get_by_text("or you have no access to it")
    missing.wait_for()
    card = missing.evaluate(CARD)
    assert card
    page.route("**/api/v1/views/**", lambda route: route.fulfill(status=500, body="{}"))
    page.goto(live_server.url + "/projects")
    failed = page.locator("main").get_by_text("This did not load")
    failed.wait_for()
    assert failed.evaluate(CARD) == card
