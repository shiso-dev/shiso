"""Helpers moved out of test_mfa_trust.py (MOD1 part 4b)."""

import importlib

import pytest
from django.urls import NoReverseMatch, clear_url_caches, reverse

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


@pytest.fixture
def trust_route(db: None) -> None:
    """allauth builds the `mfa_trust` route once per process, from the switch as it was then; a
    test that ran first with the switch off would leave the route missing for every later one.
    Build it again with the switch as this test sees it."""
    try:
        reverse("mfa_trust")
    except NoReverseMatch:
        for name in ("allauth.mfa.base.urls", "allauth.mfa.urls", "allauth.urls", "shiso.urls"):
            importlib.reload(importlib.import_module(name))
        clear_url_caches()
