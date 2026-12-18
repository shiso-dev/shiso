"""Helpers moved out of test_mfa.py (MOD1 part 4b)."""

from django.test import Client as WebClient

from base.accounts.models import Grant, Role, User
from base.tenancy.models import Client

from .setup_admin_helpers import GOOD_PASSWORD as PASSWORD

ACTIVATE = "/accounts/2fa/totp/activate/"


AUTHENTICATE = "/accounts/2fa/authenticate/"


def make_user(username: str, role: str, scope: Client | None = None) -> User:
    user = User.objects.create_user(username, f"{username}@example.com", PASSWORD)
    Grant.objects.create(user=user, role=Role.objects.get(key=role), client=scope)
    return user


def login(user: User) -> WebClient:
    client = WebClient()
    response = client.post("/accounts/login/", {"login": user.username, "password": PASSWORD})
    assert response.status_code == 302, response.content
    return client


def logged_in(client: WebClient) -> bool:
    return "_auth_user_id" in client.session
