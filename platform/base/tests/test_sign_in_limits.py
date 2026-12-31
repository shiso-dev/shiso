"""The limits of the sign-in, proven by reaching them: after the set number of wrong passwords or
two-step codes the right one is refused too, until the window has passed. An address a caller only
claims to have changes nothing."""

import time
from types import SimpleNamespace
from typing import Any

import pytest
from django.test import Client as WebClient

from base.accounts.models import User
from base.configuration.models import Setting
from base.configuration.values import forget

from .invitations_grants_helpers import make_user_without_two_step as make_user
from .mfa_flow_helpers import AUTHENTICATE, logged_in
from .mfa_helpers import add_totp, clock, code_at
from .setup_admin_helpers import GOOD_PASSWORD as PASSWORD

pytestmark = pytest.mark.django_db

LOGIN = "/accounts/login/"
TOO_MANY = "Too many failed login attempts"
START = 1_900_000_000.0


class Clock:
    """The clock of the limits only; sessions and codes keep theirs."""

    def __init__(self) -> None:
        self.now = START

    def time(self) -> float:
        return self.now


@pytest.fixture
def limits_clock(monkeypatch) -> Clock:
    held = Clock()
    stand_in = SimpleNamespace(time=held.time, monotonic=time.monotonic, sleep=time.sleep)
    monkeypatch.setattr("allauth.core.internal.ratelimit.time", stand_in)
    return held


@pytest.fixture
def person() -> User:
    return make_user("ana")


def choose(key: str, value: str) -> None:
    Setting.objects.filter(key=key).update(value=value)
    forget()


def try_password(username: str, password: str, n: int):
    """One try from a new browser; `n` gives it an address, and another one it claims to have."""
    web = WebClient(REMOTE_ADDR=f"198.51.100.{n + 1}", HTTP_X_FORWARDED_FOR=f"203.0.113.{n + 1}")
    return web, web.post(LOGIN, {"login": username, "password": password})


def refused_by_the_limit(web: WebClient, response) -> bool:
    return TOO_MANY in response.content.decode() and not logged_in(web)


@pytest.mark.parametrize("limit", [3, 5])
def test_after_the_set_number_of_wrong_passwords_the_right_one_is_refused(
    person, limits_clock, limit
):
    choose("base.login_failed_attempts", str(limit))
    for n in range(limit):  # each from another address
        web, response = try_password("ana", "wrong", n)
        assert not logged_in(web) and TOO_MANY not in response.content.decode(), n
    assert refused_by_the_limit(*try_password("ana", PASSWORD, 50))
    assert refused_by_the_limit(*try_password("ANA", PASSWORD, 51))  # no new count
    limits_clock.now = START + 299
    assert refused_by_the_limit(*try_password("ana", PASSWORD, 52))
    limits_clock.now = START + 301
    web, _ = try_password("ana", PASSWORD, 53)
    assert logged_in(web)


def test_one_try_before_the_limit_the_right_password_still_works(person, limits_clock):
    for n in range(4):
        try_password("ana", "wrong", n)
    web, _ = try_password("ana", PASSWORD, 50)
    assert logged_in(web)


def test_the_window_is_the_setting(person, limits_clock):
    choose("base.login_failed_window_seconds", "120")
    for n in range(5):
        try_password("ana", "wrong", n)
    limits_clock.now = START + 119
    assert refused_by_the_limit(*try_password("ana", PASSWORD, 50))
    limits_clock.now = START + 121
    web, _ = try_password("ana", PASSWORD, 51)
    assert logged_in(web)


def test_wrong_passwords_for_one_person_do_not_stop_another(person, limits_clock):
    make_user("ben")
    for n in range(6):
        try_password("ana", "wrong", n)
    web, _ = try_password("ben", PASSWORD, 50)
    assert logged_in(web)


# --- two-step codes -------------------------------------------------------------------------------


def try_code(username: str, code: str, n: int) -> tuple[WebClient, Any]:
    """The right password in a new browser, from another address, then this code."""
    web, response = try_password(username, PASSWORD, n)
    assert response["Location"] == AUTHENTICATE
    with clock():
        response = web.post(AUTHENTICATE, {"code": code})
    if response.status_code == 302:  # a right code: the browser follows on to finish the sign-in
        web.get(response["Location"])
    return web, response


def test_after_the_set_number_of_wrong_codes_the_right_one_is_refused(person, limits_clock):
    right = code_at(add_totp(person))
    wrong = f"{(int(right) + 500_000) % 1_000_000:06d}"  # far from the codes next to it
    for n in range(5):
        web, response = try_code("ana", wrong, n)
        assert not logged_in(web) and TOO_MANY not in response.content.decode(), n
    assert refused_by_the_limit(*try_code("ana", right, 50))
    limits_clock.now = START + 299
    assert refused_by_the_limit(*try_code("ana", right, 51))
    limits_clock.now = START + 301
    web, _ = try_code("ana", right, 52)
    assert logged_in(web)


# --- the address ----------------------------------------------------------------------------------

REAL, OTHER_REAL = "198.51.100.7", "198.51.100.8"


def from_address(settings, proxies: int, real: str, claimed: str) -> WebClient:
    """A browser at `real` that claims to be `claimed`, behind this many declared proxies."""
    settings.ALLAUTH_TRUSTED_PROXY_COUNT = proxies
    if proxies:  # the proxy adds the address it sees behind what the caller sent
        return WebClient(REMOTE_ADDR="10.0.0.2", HTTP_X_FORWARDED_FOR=f"{claimed}, {real}")
    return WebClient(REMOTE_ADDR=real, HTTP_X_FORWARDED_FOR=claimed)


@pytest.mark.parametrize("proxies", [0, 1])
def test_a_forged_address_does_not_start_a_new_count(person, limits_clock, settings, proxies):
    """Ten wrong tries a minute from one address, each for another name, so that only the address
    counts."""
    for n in range(10):
        web = from_address(settings, proxies, REAL, f"203.0.113.{n + 1}")
        response = web.post(LOGIN, {"login": f"nobody{n}", "password": "wrong"})
        assert TOO_MANY not in response.content.decode(), n
    right = {"login": "ana", "password": PASSWORD}
    web = from_address(settings, proxies, REAL, "203.0.113.99")
    assert refused_by_the_limit(web, web.post(LOGIN, right))
    elsewhere = from_address(settings, proxies, OTHER_REAL, "203.0.113.99")
    elsewhere.post(LOGIN, right)
    assert logged_in(elsewhere)  # it was the address that was refused
    limits_clock.now = START + 61
    web = from_address(settings, proxies, REAL, "203.0.113.99")
    web.post(LOGIN, right)
    assert logged_in(web)
