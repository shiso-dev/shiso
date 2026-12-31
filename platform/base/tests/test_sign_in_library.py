"""What SHISO expects of the sign-in library (django-allauth), so that a new version is noticed
when it stops doing one of these."""

import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from allauth.account.adapter import get_adapter
from allauth.account.models import EmailAddress
from django.db.models import F
from django.test import Client as WebClient
from django.urls import NoReverseMatch, reverse

from base.accounts import services
from base.accounts.models import User
from base.configuration.models import Setting
from base.configuration.values import forget

from .mfa_flow_helpers import AUTHENTICATE, logged_in, make_user
from .mfa_helpers import add_totp, clock, code_at
from .mfa_trust_helpers import asks_for_code, enter_code, sign_in
from .mfa_trust_helpers import trust_route as trust_route
from .setup_admin_helpers import GOOD_PASSWORD as PASSWORD

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("trust_route")]

LOGIN = "/accounts/login/"


@pytest.fixture
def person() -> tuple[User, str]:
    user = make_user("dev", "developer")
    return user, add_totp(user)


def trusted_browser(user: User, secret: str) -> WebClient:
    """A browser that trusted itself at the code step, then signed out; it skips the code."""
    browser = WebClient()
    assert asks_for_code(sign_in(browser, user))
    enter_code(browser, secret, 1, trust=True)
    browser.post("/accounts/logout/")
    assert not asks_for_code(sign_in(browser, user)) and logged_in(browser)
    browser.post("/accounts/logout/")
    return browser


def choose(key: str, value: str) -> None:
    Setting.objects.filter(key=key).update(value=value)
    forget()


# --- the replaced functions are still the ones called ---------------------------------------------


def test_the_epoch_alone_brings_the_code_step_back(person):
    """The browser's record stays, so only SHISO's fingerprint can refuse. "Forget all" and a
    deactivation also delete the records and would not show a fingerprint that is never asked."""
    user, secret = person
    browser = trusted_browser(user, secret)
    User.objects.filter(pk=user.pk).update(mfa_trust_epoch=F("mfa_trust_epoch") + 1)
    assert asks_for_code(sign_in(browser, user))


# --- the settings apply to the next sign-in (limit and window: test_sign_in_limits.py) ------------


def test_switching_trust_off_applies_to_an_already_trusted_browser(person):
    user, secret = person
    browser = trusted_browser(user, secret)
    choose("base.mfa_trust_enabled", "false")
    assert asks_for_code(sign_in(browser, user))


def test_a_shorter_trust_period_applies_to_the_library_cookie(person):
    """Only the library's clock moves: SHISO's own record would still pass."""
    user, secret = person
    browser = trusted_browser(user, secret)
    choose("base.mfa_trust_days", "7")
    later = SimpleNamespace(time=lambda: time.time() + 8 * 86400)
    with patch("allauth.mfa.internal.flows.trust.time", later):
        assert asks_for_code(sign_in(browser, user))


# --- the limit on codes (passwords: test_sign_in_count_per_username.py) ---------------------------


def test_wrong_codes_count_together_at_every_address_of_shiso(person, settings):
    user, secret = person
    hosts = ["shiso.example", "shiso.example:81", "SHISO.Example", "shiso.example.", "desk.example"]
    settings.ALLOWED_HOSTS = ["shiso.example", "desk.example"]
    wrong = f"{(int(code_at(secret)) + 500_000) % 1_000_000:06d}"

    def try_code(code: str, host: str, n: int) -> WebClient:
        web = WebClient(REMOTE_ADDR=f"198.51.100.{n + 1}", HTTP_HOST=host)
        assert asks_for_code(sign_in(web, user))
        with clock():
            response = web.post(AUTHENTICATE, {"code": code})
        if response.status_code == 302:
            web.get(response["Location"])
        return web

    for n, host in enumerate(hosts):
        assert not logged_in(try_code(wrong, host, n))
    assert not logged_in(try_code(code_at(secret), hosts[1], 50))


# --- a sign-in that waits at the code step --------------------------------------------------------


def waiting_browser(user: User) -> WebClient:
    browser = WebClient()
    assert asks_for_code(sign_in(browser, user))
    assert browser.get(AUTHENTICATE).status_code == 200
    return browser


def change_password(user: User, secret: str) -> None:
    """The person changes it on the password page, in a browser of their own."""
    own = WebClient()
    assert asks_for_code(sign_in(own, user))
    enter_code(own, secret, 1)
    new = PASSWORD + "x"
    response = own.post(
        "/accounts/password/change/",
        {"oldpassword": PASSWORD, "password1": new, "password2": new},
    )
    assert response.status_code == 302 and logged_in(own)


def finish(browser: WebClient, secret: str) -> None:
    """The right code, one that no other browser has used."""
    with clock(2):
        response = browser.post(AUTHENTICATE, {"code": code_at(secret, 2)})
    if response.status_code == 302 and response["Location"] != LOGIN:
        browser.get(response["Location"])


def test_a_waiting_sign_in_can_be_finished_when_nothing_changed(person):
    user, secret = person
    waiting = waiting_browser(user)
    finish(waiting, secret)
    assert logged_in(waiting)


def test_a_password_change_ends_a_waiting_sign_in(person):
    user, secret = person
    waiting = waiting_browser(user)
    change_password(user, secret)
    finish(waiting, secret)
    assert not logged_in(waiting)


def test_a_reset_sign_in_ends_a_waiting_sign_in(person):
    user, secret = person
    waiting = waiting_browser(user)
    boss = make_user("boss", "administrator")
    add_totp(boss)
    services.reset_sign_in(boss, user)
    response = waiting.get(AUTHENTICATE)
    assert (response.status_code, response["Location"]) == (302, LOGIN)
    finish(waiting, secret)
    assert not logged_in(waiting)


# --- what a newer version offers stays off --------------------------------------------------------


def test_no_code_by_mail_confirms_who_one_is(person):
    """Also for a person the library knows a confirmed address of."""
    user, _ = person
    EmailAddress.objects.create(user=user, email=user.email, verified=True, primary=True)
    offered = {method["id"] for method in get_adapter().get_reauthentication_methods(user)}
    assert offered == {"reauthenticate", "mfa_reauthenticate"}
    for name in ("request", "confirm"):
        with pytest.raises(NoReverseMatch):
            reverse(f"account_{name}_reauthentication_code")
