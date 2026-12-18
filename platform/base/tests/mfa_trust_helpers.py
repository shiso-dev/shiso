"""Helpers moved out of test_mfa_trust.py (MOD1 part 4b)."""

from base.accounts.models import User

from .mfa_flow_helpers import AUTHENTICATE
from .mfa_helpers import clock, code_at
from .setup_admin_helpers import GOOD_PASSWORD as PASSWORD


def sign_in(browser, user: User):
    return browser.post("/accounts/login/", {"login": user.username, "password": PASSWORD})


def asks_for_code(response) -> bool:
    return bool(response.status_code == 302 and response["Location"] == AUTHENTICATE)


def enter_code(browser, secret: str, steps: int, trust: bool = False):
    """Post the code (ticking "Trust this browser" if asked), then finish the sign-in."""
    with clock(steps):
        response = browser.post(
            AUTHENTICATE, {"code": code_at(secret, steps)} | ({"trust": "on"} if trust else {})
        )
    assert response.status_code == 302, response.content
    return browser.get(response["Location"])
