"""Helpers moved out of test_permission_surface.py (MOD1 part 4b)."""

from typing import Any

from base.accounts.models import Grant, Role, User

from .authority_helpers import world as world
from .invitations_grants_helpers import make_user


def principal(world: Any, role: str = "functional_consultant") -> User:
    user = make_user(f"surface-{role}")
    Grant.objects.create(user=user, role=Role.objects.get(key=role), client=world.a)
    return user
