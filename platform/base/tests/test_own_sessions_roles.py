"""Every role sees and ends its own sessions, and no other person's (SEC-13): the case table of
`/api/v1/session/sessions` for the four roles, not signed in, and another person's session."""

import pytest
from rest_framework.test import APIClient

from .mfa_flow_helpers import make_user
from .test_own_sessions import LIST, SEEN, browser_for, user_session

pytestmark = pytest.mark.django_db

ROLES = ["administrator", "functional_consultant", "developer", "operations"]


@pytest.mark.parametrize("role", ROLES)
def test_a_person_sees_only_their_own_sessions(role):
    me, other = make_user("me", role), make_user("other", role)
    browser_for(other)
    rows = browser_for(me).get(LIST).json()["sessions"]
    assert [r["id"] for r in rows] == [user_session().objects.get(user=me).pk]


@pytest.mark.parametrize("role", ROLES)
def test_a_person_ends_one_of_their_own_sessions(role):
    me = make_user("me", role)
    here, there = browser_for(me), browser_for(me)
    other = next(r for r in here.get(LIST).json()["sessions"] if not r["current"])
    assert here.delete(f"{LIST}/{other['id']}").status_code == 204
    assert there.get(SEEN).status_code in (401, 403)
    assert here.get(SEEN).status_code == 200


@pytest.mark.parametrize("role", ROLES)
def test_another_persons_session_is_not_found_and_lives_on(role):
    me, other = make_user("me", role), make_user("other", "developer")
    theirs = browser_for(other)
    row = user_session().objects.get(user=other)
    assert browser_for(me).delete(f"{LIST}/{row.pk}").status_code == 404
    assert theirs.get(SEEN).status_code == 200


def test_not_signed_in_neither_lists_nor_ends_a_session():
    other = make_user("other", "developer")
    theirs = browser_for(other)
    row = user_session().objects.get(user=other)
    assert APIClient().get(LIST).status_code in (401, 403)
    assert APIClient().delete(f"{LIST}/{row.pk}").status_code in (401, 403)
    assert theirs.get(SEEN).status_code == 200
