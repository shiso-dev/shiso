"""The sign-in page (owner, 10 Nov 2026): the app never shows Django messages, so a "signed in"
notice would wait for the next sign-in page; account messages sit below the form; and the page has
no subtitle under its heading."""

import pytest
from django.test import Client as WebClient

from base.accounts.models import User

from .setup_admin_helpers import GOOD_PASSWORD as PASSWORD

pytestmark = pytest.mark.django_db


def sign_in_page_after_signing_out() -> str:
    User.objects.create_user("plain", "plain@example.com", PASSWORD)
    client = WebClient()
    response = client.post("/accounts/login/", {"login": "plain", "password": PASSWORD})
    assert response.status_code == 302, response.content
    assert client.post("/accounts/logout/").status_code == 302
    return client.get("/accounts/login/").content.decode()


def test_signing_in_leaves_no_notice_for_the_next_sign_in_page():
    assert "Successfully signed in" not in sign_in_page_after_signing_out()


def test_account_messages_sit_below_the_form():
    page = sign_in_page_after_signing_out()
    assert "You have signed out." in page
    assert page.index('class="messages"') > page.index("</form>")


def test_the_sign_in_page_has_no_subtitle():
    page = WebClient().get("/accounts/login/").content.decode()
    assert "administrator created for you" not in page
