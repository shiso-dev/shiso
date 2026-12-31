"""MR8 / SEC-13: a person sees and ends their own sessions (allauth.usersessions), and an
administrator can sign a person out everywhere. Its table's rows go with the session's expiry."""

from datetime import timedelta
from typing import Any

import pytest
from django.apps import apps
from django.contrib.sessions.models import Session
from django.core.cache import caches
from django.core.management import call_command
from django.utils import timezone
from rest_framework.test import APIClient

from base.accounts import services
from base.accounts.models import User
from base.audit.models import AuditEvent, AuditEventType

from .invitations_grants_helpers import api_as, make_admin
from .mfa_flow_helpers import make_user
from .mfa_helpers import add_totp
from .mfa_trust_helpers import asks_for_code, enter_code, sign_in

pytestmark = pytest.mark.django_db

LIST = "/api/v1/session/sessions"
SEEN = "/api/v1/session/trusted-browsers"
G = "/api/v1/models/accounts.user"
CHROME = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0 Safari/537.36"
)


def user_session() -> Any:
    return apps.get_model("usersessions", "UserSession")


def browser_for(user: User, agent: str = CHROME) -> APIClient:
    browser = APIClient(HTTP_USER_AGENT=agent)
    secret = add_totp(user)  # keeps the one the person has
    caches["default"].clear()  # a second sign-in in the same half minute uses the same code
    assert asks_for_code(sign_in(browser, user))
    enter_code(browser, secret, steps=0)
    return browser


@pytest.fixture
def ana() -> User:
    return make_user("ana", "developer")


def test_a_sign_in_is_listed_with_its_browser_and_marked_current(ana):
    here = browser_for(ana)
    browser_for(ana, "Mozilla/5.0 (X11; Linux x86_64; rv:125.0) Gecko/20100101 Firefox/125.0")
    rows = here.get(LIST).json()["sessions"]
    assert sorted(r["label"] for r in rows) == ["Chrome on Windows", "Firefox on Linux"]
    assert [r["label"] for r in rows if r["current"]] == ["Chrome on Windows"]
    assert all({"id", "ip", "created_at", "last_seen_at"} <= set(r) for r in rows)
    assert not any("key" in name for r in rows for name in r)  # no secret


def test_only_your_own_sessions_are_listed(ana):
    bob = make_user("bob", "developer")
    browser_for(bob)
    assert len(browser_for(ana).get(LIST).json()["sessions"]) == 1


def test_ending_another_session_signs_that_browser_out(ana):
    here, there = browser_for(ana), browser_for(ana)
    other = next(r for r in here.get(LIST).json()["sessions"] if not r["current"])
    assert here.delete(f"{LIST}/{other['id']}").status_code == 204
    assert there.get(SEEN).status_code in (401, 403)
    assert here.get(SEEN).status_code == 200
    assert len(here.get(LIST).json()["sessions"]) == 1


def test_you_cannot_end_someone_elses_session(ana):
    bob = make_user("bob", "developer")
    theirs = browser_for(bob)
    row = user_session().objects.get(user=bob)
    assert browser_for(ana).delete(f"{LIST}/{row.pk}").status_code == 404
    assert theirs.get(SEEN).status_code == 200


def test_the_list_needs_a_signed_in_person():
    assert APIClient().get(LIST).status_code in (401, 403)


# --- sign out everywhere (administrators) ----------------------------------------------------


def test_an_administrator_signs_a_person_out_everywhere_and_the_password_still_works(ana):
    admin = make_admin()
    first, second = browser_for(ana), browser_for(ana)
    response = api_as(admin).post(f"{G}/{ana.pk}/actions/sign_out_everywhere", {}, format="json")
    assert response.status_code == 200, response.content
    assert first.get(SEEN).status_code in (401, 403) and second.get(SEEN).status_code in (401, 403)
    assert not user_session().objects.filter(user=ana).exists()
    assert User.objects.get(pk=ana.pk).has_usable_password()
    assert browser_for(ana).get(SEEN).status_code == 200  # signing in again works
    event = AuditEvent.objects.get(action="person.signed_out_everywhere")
    assert (event.actor, event.target_id, event.detail) == (
        admin,
        str(ana.pk),
        {"username": "ana"},
    )
    assert AuditEventType.objects.filter(action="person.signed_out_everywhere").exists()


def test_only_an_administrator_may_sign_a_person_out_everywhere(ana):
    bob = make_user("bob", "developer")
    mine = browser_for(ana)
    response = api_as(bob).post(f"{G}/{ana.pk}/actions/sign_out_everywhere", {}, format="json")
    assert response.status_code in (403, 404)
    assert mine.get(SEEN).status_code == 200
    with pytest.raises(Exception) as caught:
        services.sign_out_everywhere(bob, ana)
    assert "PermissionDenied" in type(caught.value).__name__


# --- rows go when the session goes ------------------------------------------------------------


def test_the_daily_session_prune_also_removes_the_usersession_rows_of_expired_sessions(ana):
    live, dead = browser_for(ana), browser_for(ana)
    assert live.get(SEEN).status_code == 200
    rows = list(user_session().objects.filter(user=ana).order_by("id"))
    assert len(rows) == 2
    Session.objects.filter(session_key=rows[1].session_key).update(
        expire_date=timezone.now() - timedelta(hours=1)
    )
    call_command("prune", "prune_sessions")
    assert list(user_session().objects.filter(user=ana).values_list("pk", flat=True)) == [
        rows[0].pk
    ]
    assert dead is not None
