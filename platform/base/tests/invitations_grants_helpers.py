"""Helpers moved out of test_invitations_grants.py (MOD1 part 4b)."""

from allauth.mfa.models import Authenticator
from rest_framework.test import APIClient

from base.accounts.models import Grant, Role, User

from .mfa_helpers import add_totp
from .setup_admin_helpers import GOOD_PASSWORD as PASSWORD


def make_user(username: str) -> User:
    # The same name gives the same person back (a test that changes settings twice as "changer").
    found = User.objects.filter(username=username).first()
    if found is not None:
        return found
    user = User.objects.create_user(username, f"{username}@example.com", PASSWORD)
    add_totp(user)  # every person has two-step sign-in (0181)
    return user


def make_user_without_two_step(username: str) -> User:
    user = make_user(username)
    Authenticator.objects.filter(user=user).delete()
    return user


def make_admin(username: str = "boss") -> User:
    user = make_user(username)
    Grant.objects.create(user=user, role=Role.objects.get(key="administrator"))
    return user


def api_as(user: User) -> APIClient:
    client = APIClient()
    client.force_authenticate(user)
    return client


def require_mfa_for(*roles: str) -> None:
    """Set the roles that need two-step sign-in, as the setting base.mfa_required_roles."""
    from base.configuration.models import Setting
    from base.configuration.values import forget

    Setting.objects.filter(key="base.mfa_required_roles").update(value=",".join(roles))
    forget()
