"""MR8 / SEC-2: an administrator can recover a person who lost their password or phone.

One audited `services.reset_sign_in`: it removes the password and the authenticators, ends trusted
browsers and sessions, and issues a one-use link through the invitation path. `manage.py
reset_sign_in` calls the same service for the last administrator. allauth's own reset pages stay
unmounted until mail exists, so there is one recovery path."""

import re
from io import StringIO

import pytest
from allauth.mfa.models import Authenticator
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.urls import NoReverseMatch, reverse
from rest_framework.test import APIClient

from base.accounts import services
from base.accounts.models import AccountToken, TrustedBrowser, User
from base.audit.models import AuditEvent, AuditEventType

from .invitations_grants_helpers import api_as, make_admin
from .mfa_flow_helpers import make_user
from .mfa_helpers import add_totp
from .mfa_trust_helpers import asks_for_code, enter_code, sign_in
from .setup_admin_helpers import GOOD_PASSWORD as PASSWORD

pytestmark = pytest.mark.django_db

G = "/api/v1/models/accounts.user"
NEW_PASSWORD = PASSWORD + "-fresh7"
SEEN = "/api/v1/session/trusted-browsers"  # answers 200 only to a signed-in person


@pytest.fixture
def admin() -> User:
    return make_admin()


@pytest.fixture
def person() -> tuple[User, str]:
    user = make_user("dev", "developer")
    return user, add_totp(user)


def signed_in_with_trust(user: User, secret: str) -> APIClient:
    browser = APIClient()
    assert asks_for_code(sign_in(browser, user))
    enter_code(browser, secret, 1, trust=True)
    assert browser.get(SEEN).status_code == 200
    return browser


def reset(admin: User, person: User) -> str:
    response = api_as(admin).post(f"{G}/{person.pk}/actions/reset_sign_in", {}, format="json")
    assert response.status_code == 201, response.content
    return str(response.json()["activation_url"]).rsplit("/", 1)[1]


def test_reset_removes_password_authenticators_trusted_browsers_and_sessions(admin, person):
    user, secret = person
    browser = signed_in_with_trust(user, secret)
    epoch = User.objects.get(pk=user.pk).mfa_trust_epoch
    reset(admin, user)
    user.refresh_from_db()
    assert not user.has_usable_password()
    assert not Authenticator.objects.filter(user=user).exists()
    assert not TrustedBrowser.objects.filter(user=user).exists()
    assert user.mfa_trust_epoch > epoch
    assert browser.get(SEEN).status_code in (401, 403)  # the open session ended


def test_the_old_password_no_longer_signs_in(admin, person):
    user, _ = person
    reset(admin, user)
    browser = APIClient()
    sign_in(browser, user)
    assert browser.get(SEEN).status_code in (401, 403)


def test_the_link_sets_a_new_password_once_and_the_person_signs_in_without_a_code(admin, person):
    user, secret = person
    raw = reset(admin, user)
    token = AccountToken.objects.get(user=user, used_at__isnull=True)
    assert token.purpose == AccountToken.Purpose.INVITE  # the existing invitation path
    link = APIClient()
    done = link.post(
        f"/invite/{raw}", {"new_password1": NEW_PASSWORD, "new_password2": NEW_PASSWORD}
    )
    assert done.status_code == 302, done.content
    assert APIClient().get(f"/invite/{raw}").status_code == 404  # one use
    browser = APIClient()
    response = browser.post("/accounts/login/", {"login": user.username, "password": NEW_PASSWORD})
    assert response.status_code == 302 and not asks_for_code(response)
    assert browser.get(SEEN).json()["code"] == "two_step_required"


def test_a_second_reset_replaces_the_first_link(admin, person):
    user, _ = person
    first = reset(admin, user)
    second = reset(admin, user)
    assert APIClient().get(f"/invite/{first}").status_code == 404
    assert APIClient().get(f"/invite/{second}").status_code == 200


def test_the_response_is_not_cached_and_the_audit_row_has_no_secret(admin, person):
    user, _ = person
    response = api_as(admin).post(f"{G}/{user.pk}/actions/reset_sign_in", {}, format="json")
    assert response["Cache-Control"] == "no-store"
    raw = response.json()["activation_url"].rsplit("/", 1)[1]
    event = AuditEvent.objects.get(action="person.sign_in_reset")
    assert (event.actor, event.target_id, event.outcome) == (admin, str(user.pk), "success")
    assert event.detail == {"username": user.username}
    assert raw not in str(list(AuditEvent.objects.values()))
    assert AuditEventType.objects.filter(action="person.sign_in_reset").exists()


def test_only_an_administrator_may_reset_and_a_refusal_is_audited(admin, person):
    user, _ = person
    other = make_user("other", "developer")
    before = AuditEvent.objects.filter(action="api.denied", outcome="denied").count()
    response = api_as(other).post(f"{G}/{user.pk}/actions/reset_sign_in", {}, format="json")
    assert response.status_code in (403, 404)
    assert AuditEvent.objects.filter(action="api.denied", outcome="denied").count() == before + 1
    user.refresh_from_db()
    assert user.has_usable_password()
    assert Authenticator.objects.filter(user=user).exists()
    with pytest.raises(PermissionDenied):
        services.reset_sign_in(other, user)


def test_a_person_cannot_reset_themselves_through_the_api(admin):
    second = make_admin("second")
    response = api_as(second).post(f"{G}/{second.pk}/actions/reset_sign_in", {}, format="json")
    assert response.status_code == 400
    assert Authenticator.objects.filter(user=second).exists()
    with pytest.raises(ValidationError):
        services.reset_sign_in(second, second)


def test_a_service_account_cannot_be_reset(admin):
    sa = services.create_service_account(admin, admin, "ci")
    with pytest.raises(ValidationError):
        services.reset_sign_in(admin, sa)


def test_the_person_shows_the_action_and_the_reason_it_is_refused(admin, person):
    user, _ = person
    user.is_active = True
    user.save()
    shown = api_as(admin).get(f"{G}/{user.pk}").json()["actions"]
    assert shown["reset_sign_in"]["allowed"] is True
    assert shown["sign_out_everywhere"]["allowed"] is True
    mine = api_as(admin).get(f"{G}/{admin.pk}").json()["actions"]
    assert mine["reset_sign_in"]["allowed"] is False and mine["reset_sign_in"]["reason"]


def test_the_buttons_are_declared_destructive_with_a_confirm_sentence():
    from base.view_engine.declarations import Button, walk
    from base.view_engine.registry import declarations

    buttons = {
        b.action: b for b in walk(declarations()["accounts.User"].form) if isinstance(b, Button)
    }
    for name in ("reset_sign_in", "sign_out_everywhere"):
        assert buttons[name].kind == "menu" and buttons[name].destructive is True
        assert str(buttons[name].confirm).strip()


# --- the command, for the last administrator -------------------------------------------------


def test_the_command_resets_the_last_administrator_and_prints_the_link(admin):
    out = StringIO()
    call_command("reset_sign_in", admin.username, stdout=out)
    raw = re.search(r"/invite/(\S+)", out.getvalue()).group(1)  # type: ignore[union-attr]
    admin.refresh_from_db()
    assert not admin.has_usable_password()
    assert not Authenticator.objects.filter(user=admin).exists()
    event = AuditEvent.objects.get(action="person.sign_in_reset")
    assert event.actor == services.system_actor() and event.target_id == str(admin.pk)
    assert raw not in str(list(AuditEvent.objects.values()))
    assert APIClient().get(f"/invite/{raw}").status_code == 200


def test_the_command_refuses_an_unknown_person():
    from django.core.management.base import CommandError

    with pytest.raises(CommandError):
        call_command("reset_sign_in", "nobody", stdout=StringIO())


# --- one recovery path: allauth's reset pages are not mounted ---------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "/accounts/password/reset/",
        "/accounts/password/reset/done/",
        "/accounts/password/reset/key/abc-def/",
        "/accounts/password/reset/key/done/",
    ],
)
def test_allauths_password_reset_pages_are_gone(path):
    assert APIClient().get(path).status_code == 404


def test_the_password_reset_route_names_are_gone():
    with pytest.raises(NoReverseMatch):
        reverse("account_reset_password")
