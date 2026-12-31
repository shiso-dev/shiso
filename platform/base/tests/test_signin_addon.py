"""An add-on extends the sign-in controller (MOD1 part 3, test c).

Run with `--ds=tests.signin_settings`, which loads `tests/addons/signin_example` through
SHISO_ADDONS_PATH. Under the normal settings no add-on is loaded and these tests are skipped.
"""

import os

import pytest
from django.test import Client as WebClient
from django.urls import resolve

from .mfa_flow_helpers import ACTIVATE, login, make_user
from .mfa_helpers import add_totp

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.skipif(
        os.environ.get("DJANGO_SETTINGS_MODULE") != "tests.signin_settings",
        reason="signin_example is loaded only by tests.signin_settings",
    ),
]

LINE = "Signed in through the example add-on"


def test_the_sign_in_page_shows_the_add_ons_line():
    response = WebClient().get("/accounts/login/")
    assert response.status_code == 200
    assert LINE in response.content.decode()
    assert resolve("/accounts/login/").func.__module__.startswith("signin_example.")


def test_a_wrong_password_page_still_shows_it_and_sign_in_still_works():
    user = make_user("boss", "developer")
    bad = WebClient().post("/accounts/login/", {"login": user.username, "password": "wrong"})
    assert bad.status_code == 200 and LINE in bad.content.decode()
    assert login(user)


def test_an_add_on_route_goes_through_the_two_step_gate():
    client = login(make_user("root", "administrator"))  # no two-step set up
    response = client.get("/signin-example/status")
    assert (response.status_code, response["Location"]) == (302, ACTIVATE)
    dev = make_user("dev", "developer")
    signed_in = login(dev)
    add_totp(dev)  # judged on the next question
    ok = signed_in.get("/signin-example/status")
    assert (ok.status_code, ok.content) == (200, b"example add-on")
