"""A dead setup link says what to do, and a refused password stands under its own field."""

import pytest
from django.test import Client as WebClient

from base.tests.m02_world import ensure_roles
from base.tests.setup_admin_helpers import GOOD_PASSWORD

from .test_sign_pages import link, shown

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def roles():
    ensure_roles()


def test_a_dead_setup_link_says_how_to_get_another():
    page = shown(WebClient().get("/setup/not-a-real-token"))
    assert "A setup link works once, for 30 minutes." in page
    assert "If your password is set, sign in." in page
    assert "run setup_admin again on the SHISO server" in page
    assert "person who created it" not in page


def test_a_dead_invitation_sends_to_its_sender():
    page = shown(WebClient().get("/invite/not-a-real-token"))
    assert "Ask the person who created it for a new link." in page
    assert "setup_admin" not in page


def refused_fields(password: str, again: str) -> set[str]:
    data = {"new_password1": password, "new_password2": again}
    return set(WebClient().post(link("invite"), data).context["form"].errors)


def test_a_rule_refuses_under_the_password():
    assert refused_fields("password123", "password123") == {"new_password1"}


def test_two_different_passwords_are_refused_under_the_repetition():
    assert refused_fields(GOOD_PASSWORD, GOOD_PASSWORD + "x") == {"new_password2"}
