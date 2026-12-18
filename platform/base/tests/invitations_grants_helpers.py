"""Helpers moved out of test_invitations_grants.py (MOD1 part 4b)."""

from rest_framework.test import APIClient

from base.accounts.models import Grant, Role, User

from .mfa_helpers import add_totp
from .setup_admin_helpers import GOOD_PASSWORD as PASSWORD


def make_user(username: str) -> User:
    return User.objects.create_user(username, f"{username}@example.com", PASSWORD)


def make_admin(username: str = "boss") -> User:
    user = make_user(username)
    Grant.objects.create(user=user, role=Role.objects.get(key="administrator"))
    add_totp(user)  # administrator authority needs MFA (P08)
    return user


def api_as(user: User) -> APIClient:
    client = APIClient()
    client.force_authenticate(user)
    return client
