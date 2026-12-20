"""U6g: "Trust this browser" at the code step skips the code next time (decision 0138)."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from allauth.mfa.models import Authenticator
from rest_framework.test import APIClient

from base.accounts import services
from base.accounts.models import User
from base.audit.models import AuditEvent
from base.configuration.models import Setting
from base.configuration.values import forget
from base.tests.authority_helpers import world as world
from base.tests.mfa_flow_helpers import AUTHENTICATE, logged_in, make_user
from base.tests.mfa_helpers import add_totp, clock, code_at
from base.tests.mfa_trust_helpers import asks_for_code, enter_code, sign_in
from base.tests.mfa_trust_helpers import trust_route as trust_route
from base.tests.operations_helpers import body, client_target, post
from base.tests.setup_admin_helpers import GOOD_PASSWORD as PASSWORD
from fleet.operations.models import Operation

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("trust_route")]

TRUST_COOKIE = "mfa_trusted"


def trusted_browser(user: User, secret: str, steps: int = 1) -> APIClient:
    """A browser that trusted itself at the code step, then signed out."""
    browser = APIClient()
    assert asks_for_code(sign_in(browser, user))
    enter_code(browser, secret, steps, trust=True)
    assert logged_in(browser)
    assert not browser.session.get_expire_at_browser_close()
    browser.post("/accounts/logout/")
    assert not logged_in(browser)
    return browser


@pytest.fixture
def person() -> tuple[User, str]:
    user = make_user("dev", "developer")
    return user, add_totp(user)


def code_page(browser, user: User) -> str:
    """The code step as the browser sees it after a correct password."""
    assert asks_for_code(sign_in(browser, user))
    return str(browser.get(AUTHENTICATE).content.decode())


def test_the_password_page_has_no_remember_or_trust_box():
    page = APIClient().get("/accounts/login/").content.decode()
    assert "remember" not in page.lower() and "trust this browser" not in page.lower()


def test_the_code_step_offers_trust_this_browser_with_its_period(person):
    user, _ = person
    page = code_page(APIClient(), user)
    assert 'name="trust"' in page and "Trust this browser" in page
    assert "30 days" in page and 'aria-describedby="id_trust_helptext"' in page


def test_trusting_at_the_code_step_skips_the_code_and_shows_no_box_next_time(person):
    user, secret = person
    browser = trusted_browser(user, secret)
    response = sign_in(browser, user)
    assert not asks_for_code(response) and logged_in(browser)
    browser.post("/accounts/logout/")
    assert "trust" not in browser.get("/accounts/login/").content.decode().lower()


def test_an_untrusted_browser_gets_the_code_step_with_the_box(person):
    user, secret = person
    browser = APIClient()
    assert asks_for_code(sign_in(browser, user))
    enter_code(browser, secret, 1)  # the box left unticked
    assert logged_in(browser) and TRUST_COOKIE not in browser.cookies
    assert not browser.session.get_expire_at_browser_close()  # trust never decides the session
    browser.post("/accounts/logout/")
    assert "Trust this browser" in code_page(browser, user)


def test_the_period_in_the_help_text_follows_the_setting(person):
    user, _ = person
    # the store, not Django settings
    Setting.objects.filter(key="base.mfa_trust_days").update(value="7")
    forget()
    assert "7 days" in code_page(APIClient(), user)


def test_another_browser_is_asked_for_the_code(person):
    user, secret = person
    trusted_browser(user, secret)
    assert asks_for_code(sign_in(APIClient(), user))


def test_trust_lasts_thirty_days(person):
    user, secret = person
    browser = trusted_browser(user, secret)
    cookie = browser.cookies[TRUST_COOKIE]
    assert (cookie["max-age"], cookie["httponly"], cookie["samesite"]) == (
        int(timedelta(days=30).total_seconds()),
        True,
        "Lax",
    )
    import time as real_time

    def later(days: int):
        fake = SimpleNamespace(time=lambda: real_time.time() + days * 86400)
        return patch("allauth.mfa.internal.flows.trust.time", fake)

    with later(29):
        assert not asks_for_code(sign_in(browser, user))
    browser.post("/accounts/logout/")
    with later(31):
        assert asks_for_code(sign_in(browser, user))


def test_a_password_change_ends_trust(person):
    user, secret = person
    browser = trusted_browser(user, secret)
    user.set_password(PASSWORD + "x")
    user.save()
    response = browser.post(
        "/accounts/login/", {"login": user.username, "password": PASSWORD + "x"}
    )
    assert asks_for_code(response)


def test_an_mfa_reset_ends_trust(person):
    user, secret = person
    browser = trusted_browser(user, secret)
    Authenticator.objects.filter(user=user).delete()
    add_totp(user)
    assert asks_for_code(sign_in(browser, user))


def test_deactivating_and_reactivating_ends_trust(person):
    user, secret = person
    browser = trusted_browser(user, secret)
    boss = make_user("boss", "administrator")
    add_totp(boss)
    services.deactivate_person(boss, user)
    services.reactivate_person(boss, user)
    assert asks_for_code(sign_in(browser, user))


# The Two-step sign-in page's form and the Security settings page's button (owner, 12 November).
FORGET = [("/accounts/2fa/forget-trusted/", 302), ("/api/v1/session/forget-trusted-browsers", 204)]


@pytest.mark.parametrize(("url", "status"), FORGET)
def test_forget_trusted_browsers_ends_trust_everywhere_and_is_audited(person, url, status):
    user, secret = person
    one = trusted_browser(user, secret, 1)
    two = trusted_browser(user, secret, 2)
    browser = APIClient()
    browser.force_login(user)
    assert browser.post(url).status_code == status
    assert asks_for_code(sign_in(one, user))
    assert asks_for_code(sign_in(two, user))
    assert AuditEvent.objects.filter(actor=user, action="mfa.trust_forgotten").count() == 1


@pytest.mark.parametrize(("url", "status"), [(FORGET[0][0], 302), (FORGET[1][0], 403)])
def test_forget_needs_a_signed_in_person(url, status):
    assert APIClient().post(url).status_code == status
    assert not AuditEvent.objects.filter(action="mfa.trust_forgotten").exists()


def test_trust_is_audited(person):
    user, secret = person
    trusted_browser(user, secret)
    assert AuditEvent.objects.filter(actor=user, action="mfa.browser_trusted").count() == 1


def test_a_copied_or_forged_cookie_does_not_skip_another_persons_code(person):
    user, secret = person
    other = make_user("other", "developer")
    add_totp(other)
    cookie = trusted_browser(user, secret).cookies[TRUST_COOKIE].value
    thief = APIClient()
    thief.cookies[TRUST_COOKIE] = cookie
    assert asks_for_code(sign_in(thief, other))
    thief.cookies[TRUST_COOKIE] = cookie[:-3] + "abc"  # tampered signature
    assert asks_for_code(sign_in(thief, user))


def test_the_trust_page_is_not_reachable_without_a_pending_sign_in():
    assert APIClient().get("/accounts/2fa/trust/").status_code == 302


def test_a_trusted_browser_still_needs_the_code_to_approve_production(world):
    # Decision 0147 (amends 0138 point 7): signing in needs the password only, approving does not.
    admin = make_user("boss", "administrator")
    secret = add_totp(admin)
    browser = trusted_browser(admin, secret)
    assert not asks_for_code(sign_in(browser, admin))  # password only
    assert services.is_administrator(admin)
    created = post(browser, body(targets=[client_target(world.a)]))
    assert created.status_code == 202, created.content
    op = Operation.objects.get()
    url, payload = (
        f"/api/v1/models/operations.operation/{op.pk}/actions/approve",
        {"plan_revision": 1},
    )
    assert browser.post(url, payload, format="json").status_code == 400
    with clock():
        response = browser.post(url, payload | {"code": code_at(secret)}, format="json")
    assert (response.status_code, response.json()["state"]) == (200, "queued")


def test_a_session_without_a_code_step_also_outlasts_the_browser():
    user = make_user("plain", "developer")
    browser = APIClient()
    assert not asks_for_code(sign_in(browser, user)) and logged_in(browser)
    assert not browser.session.get_expire_at_browser_close()
