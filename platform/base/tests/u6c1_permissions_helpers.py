"""Helpers moved out of test_u6c1_permissions.py (MOD1 part 4b)."""

from base.accounts.models import Grant, Role, User

from .authority_helpers import world as world
from .invitations_grants_helpers import make_user


def dev(world, name: str = "dev", **scope) -> User:
    user = make_user(name)
    Grant.objects.create(
        user=user, role=Role.objects.get(key="developer"), **(scope or {"client": world.a})
    )
    return user
