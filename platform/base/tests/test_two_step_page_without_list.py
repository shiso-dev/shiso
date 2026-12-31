"""Decision 0022 (22 Dec): the trusted browsers list lives in Preferences only. Allauth's
Two-step sign-in page leads to Preferences once two-step is on (owner, 23 Dec), and only answers
itself for a person without it. The turn-off page says
"Turn off two-step sign-in" on its title, heading and button."""

from datetime import timedelta

import pytest
from django.test import Client as WebClient
from django.utils import timezone

from base.accounts.models import TrustedBrowser, User
from base.tests.invitations_grants_helpers import require_mfa_for

from .mfa_flow_helpers import login, make_user
from .test_mfa import enrol

pytestmark = pytest.mark.django_db
INDEX = "/accounts/2fa/"
DEACTIVATE = "/accounts/2fa/totp/deactivate/"
ACTIVATE = "/accounts/2fa/totp/activate/"


def trusted(user: User, label: str) -> TrustedBrowser:
    return TrustedBrowser.objects.create(
        user=user,
        token_hash=f"hash-{user.username}-{label}".ljust(64, "0"),
        label=label,
        expires_at=timezone.now() + timedelta(days=30),
    )


def test_the_page_leads_to_preferences_when_two_step_is_on():
    require_mfa_for("administrator")
    dev = make_user("dev", "developer")
    client = login(dev)
    enrol(client)
    sent = client.get(INDEX, {"next": "https://evil.example/"})
    assert (sent.status_code, sent["Location"]) == (302, "/preferences#tab=security")


def test_the_forget_routes_of_the_page_are_gone():
    dev = make_user("dev", "developer")
    row = trusted(dev, "Chrome on Windows")
    web = login(dev)
    assert web.post(f"/accounts/2fa/forget-trusted/{row.pk}").status_code == 404
    assert web.post("/accounts/2fa/forget-trusted/").status_code == 404
    assert TrustedBrowser.objects.filter(pk=row.pk).exists()


def test_a_person_who_must_still_set_up_reaches_the_set_up_page_without_a_loop():
    require_mfa_for("administrator")
    boss = make_user("boss", "administrator")
    client = login(boss)
    sent = client.get(
        "/preferences"
    )  # every other page goes to set-up; set-up and this page answer
    assert (sent.status_code, sent["Location"]) == (302, ACTIVATE)
    assert client.get(ACTIVATE).status_code in (200, 302)
    page = client.get(INDEX)
    assert page.status_code == 200
    assert f'href="{ACTIVATE}"' in page.content.decode()


def test_the_turn_off_page_and_its_button_use_the_same_words():
    require_mfa_for("administrator")
    dev = make_user("dev", "developer")
    client = login(dev)
    enrol(client)
    page = client.get(DEACTIVATE).content.decode()
    assert page.count("Turn off two-step sign-in") >= 3  # title, heading, button
    assert "Deactivate authenticator app" not in page


def test_a_signed_out_person_still_cannot_open_the_page():
    response = WebClient().get(INDEX)
    assert response.status_code == 302 and "/accounts/login/" in response["Location"]
