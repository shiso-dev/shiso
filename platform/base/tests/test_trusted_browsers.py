"""U6g2: the list of trusted browsers, each with its own Forget (decision 0138)."""

from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from base.accounts import services
from base.accounts.models import TrustedBrowser, User
from base.accounts.trusted_browsers import label_for
from base.audit.models import AuditEvent

from .mfa_flow_helpers import make_user
from .mfa_helpers import add_totp
from .mfa_trust_helpers import asks_for_code, enter_code, sign_in
from .mfa_trust_helpers import trust_route as trust_route
from .setup_admin_helpers import GOOD_PASSWORD as PASSWORD

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("trust_route")]

LIST = "/api/v1/session/trusted-browsers"
CHROME = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0 Safari/537.36"
)
SAFARI_IPHONE = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.4 Mobile/15E148 Safari/604.1"
)
FIREFOX_LINUX = "Mozilla/5.0 (X11; Linux x86_64; rv:125.0) Gecko/20100101 Firefox/125.0"
EDGE = CHROME + " Edg/124.0"


@pytest.fixture
def person() -> tuple[User, str]:
    user = make_user("dev", "developer")
    return user, add_totp(user)


def trusted(user: User, secret: str, steps: int, agent: str = CHROME) -> APIClient:
    """A browser that trusted itself at the code step, then signed out."""
    browser = APIClient(HTTP_USER_AGENT=agent)
    assert asks_for_code(sign_in(browser, user))
    enter_code(browser, secret, steps, trust=True)
    browser.post("/accounts/logout/")
    return browser


def signed_in(user: User, browser: APIClient) -> APIClient:
    """The same browser (its cookies), signed in again without a code."""
    assert not asks_for_code(sign_in(browser, user))
    return browser


@pytest.mark.parametrize(
    ("agent", "label"),
    [
        (CHROME, "Chrome on Windows"),
        (SAFARI_IPHONE, "Safari on iPhone"),
        (FIREFOX_LINUX, "Firefox on Linux"),
        (EDGE, "Edge on Windows"),
        ("", "Unknown browser"),
        ("curl/8.0", "Unknown browser"),
    ],
)
def test_the_label_comes_from_the_user_agent(agent, label):
    assert label_for(agent) == label


def test_two_browsers_are_listed_with_this_one_marked(person):
    user, secret = person
    one = trusted(user, secret, 1, CHROME)
    trusted(user, secret, 2, SAFARI_IPHONE)
    signed_in(user, one)
    rows = one.get(LIST).json()["browsers"]
    assert sorted(r["label"] for r in rows) == ["Chrome on Windows", "Safari on iPhone"]
    assert [r["label"] for r in rows if r["current"]] == ["Chrome on Windows"]
    assert set(rows[0]) == {"id", "label", "created_at", "last_used_at", "expires_at", "current"}


def test_forgetting_one_browser_asks_that_one_for_the_code_and_not_the_other(person):
    user, secret = person
    one = trusted(user, secret, 1, CHROME)
    two = trusted(user, secret, 2, SAFARI_IPHONE)
    signed_in(user, one)
    rows = one.get(LIST).json()["browsers"]
    mine = next(r for r in rows if r["current"])
    other = next(r for r in rows if not r["current"])
    assert one.delete(f"{LIST}/{other['id']}").status_code == 204  # the other one, from here
    one.post("/accounts/logout/")
    assert asks_for_code(sign_in(two, user))
    assert not asks_for_code(sign_in(one, user))
    assert TrustedBrowser.objects.filter(pk=mine["id"]).exists()
    audit = AuditEvent.objects.get(actor=user, action="mfa.trust_forgotten")
    assert audit.detail["label"] == "Safari on iPhone"


def test_forgetting_this_browser_asks_it_for_the_code(person):
    user, secret = person
    one = trusted(user, secret, 1)
    signed_in(user, one)
    row = one.get(LIST).json()["browsers"][0]
    assert one.delete(f"{LIST}/{row['id']}").status_code == 204
    one.post("/accounts/logout/")
    assert asks_for_code(sign_in(one, user))


def test_forget_all_asks_both_and_deletes_the_records(person):
    user, secret = person
    one = trusted(user, secret, 1)
    two = trusted(user, secret, 2)
    browser = APIClient()
    browser.force_login(user)
    assert browser.post("/api/v1/session/forget-trusted-browsers").status_code == 204
    assert not TrustedBrowser.objects.filter(user=user).exists()
    assert asks_for_code(sign_in(one, user)) and asks_for_code(sign_in(two, user))


def test_the_two_step_page_forgets_one_and_lists_them(person):
    user, secret = person
    one = trusted(user, secret, 1)
    two = trusted(user, secret, 2, SAFARI_IPHONE)
    signed_in(user, one)
    page = one.get("/accounts/2fa/").content.decode()
    assert "Chrome on Windows" in page and "Safari on iPhone" in page
    pk = TrustedBrowser.objects.get(label="Safari on iPhone").pk
    assert one.post(f"/accounts/2fa/forget-trusted/{pk}").status_code == 302
    one.post("/accounts/logout/")
    assert asks_for_code(sign_in(two, user))
    assert not asks_for_code(sign_in(one, user))


def test_a_copied_browser_cookie_does_not_skip_another_persons_code(person):
    user, secret = person
    other = make_user("other", "developer")
    add_totp(other)
    browser = trusted(user, secret, 1)
    assert asks_for_code(sign_in(browser, other))


def test_a_record_of_another_user_is_not_enough(person):
    """Even with allauth's own trust passing, the token must match a record of this user."""
    user, secret = person
    browser = trusted(user, secret, 1)
    TrustedBrowser.objects.update(user=make_user("other", "developer"))
    assert asks_for_code(sign_in(browser, user))


def test_an_expired_record_asks_for_the_code_and_is_hidden_on_read(person):
    user, secret = person
    browser = trusted(user, secret, 1)
    TrustedBrowser.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    assert asks_for_code(sign_in(browser, user))
    enter_code(browser, secret, 2, trust=True)
    TrustedBrowser.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    assert browser.get(LIST).json()["browsers"] == []
    assert TrustedBrowser.objects.exists()  # only the prune deletes, 30 days after expiry


def test_the_list_never_shows_another_persons_browsers(person):
    user, secret = person
    other = make_user("other", "developer")
    trusted(other, add_totp(other), 1, FIREFOX_LINUX)
    mine = trusted(user, secret, 2)
    signed_in(user, mine)
    rows = mine.get(LIST).json()["browsers"]
    assert [r["label"] for r in rows] == ["Chrome on Windows"]
    assert "token" not in str(rows).lower()


def test_delete_of_another_persons_id_is_404_and_changes_nothing(person):
    user, secret = person
    other = make_user("other", "developer")
    trusted(other, add_totp(other), 1)
    mine = trusted(user, secret, 2)
    signed_in(user, mine)
    theirs = TrustedBrowser.objects.get(user=other)
    assert mine.delete(f"{LIST}/{theirs.pk}").status_code == 404
    assert mine.delete(f"{LIST}/999999").status_code == 404
    assert TrustedBrowser.objects.filter(pk=theirs.pk).exists()


def test_the_api_needs_a_signed_in_person():
    assert APIClient().get(LIST).status_code == 403
    assert APIClient().delete(f"{LIST}/1").status_code == 403


def test_a_trusted_sign_in_updates_last_used(person):
    user, secret = person
    browser = trusted(user, secret, 1)
    TrustedBrowser.objects.update(last_used_at=timezone.now() - timedelta(days=3))
    signed_in(user, browser)
    assert TrustedBrowser.objects.get().last_used_at > timezone.now() - timedelta(minutes=1)


def test_the_cookie_holds_a_token_whose_hash_is_stored(person):
    user, secret = person
    browser = trusted(user, secret, 1)
    cookie = browser.cookies["shiso_trusted_browser"]
    assert (cookie["httponly"], cookie["samesite"], cookie["max-age"]) == (
        True,
        "Lax",
        int(timedelta(days=30).total_seconds()),
    )
    assert cookie.value != TrustedBrowser.objects.get().token_hash


def test_trusting_the_same_browser_again_does_not_add_a_row(person):
    user, secret = person
    browser = trusted(user, secret, 1)
    TrustedBrowser.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    assert asks_for_code(sign_in(browser, user))
    enter_code(browser, secret, 3, trust=True)
    assert TrustedBrowser.objects.count() == 1


def test_deactivation_clears_the_records(person):
    user, secret = person
    trusted(user, secret, 1)
    boss = make_user("boss", "administrator")
    add_totp(boss)
    services.deactivate_person(boss, user)
    assert not TrustedBrowser.objects.filter(user=user).exists()


def test_a_password_change_clears_the_records(person):
    user, secret = person
    browser = trusted(user, secret, 1)
    signed_in(user, browser)
    response = browser.post(
        "/accounts/password/change/",
        {"oldpassword": PASSWORD, "password1": PASSWORD + "x9!", "password2": PASSWORD + "x9!"},
    )
    assert response.status_code == 302, response.content
    assert not TrustedBrowser.objects.filter(user=user).exists()


def test_an_mfa_reset_clears_the_records(person):
    from allauth.mfa import signals
    from allauth.mfa.models import Authenticator

    user, secret = person
    trusted(user, secret, 1)
    authenticator = Authenticator.objects.get(user=user)
    signals.authenticator_reset.send(sender=Authenticator, user=user, authenticator=authenticator)
    assert not TrustedBrowser.objects.filter(user=user).exists()
