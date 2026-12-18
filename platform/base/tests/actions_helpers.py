"""Helpers moved out of test_actions.py (MOD1 part 4b)."""

from typing import Any

from base.accounts import services as accounts
from base.accounts.models import Grant, Role, RoleCapability, User

from .invitations_grants_helpers import make_user

ROLES = (
    "administrator",
    "developer",
    "operations",
    "functional_consultant",
    "adopter",
    "approver",
    "service_account",
)


def actor(world: Any, role: str, admin: User) -> User:
    if role == "administrator":
        return admin
    user = make_user(f"action-{role}")
    key = "developer" if role in {"adopter", "approver", "service_account"} else role
    Grant.objects.create(user=user, role=Role.objects.get(key=key), client=world.a)
    if role == "adopter":
        for capability, level in (("adopt_inventory", "assigned"), ("discover_hosts", "all")):
            RoleCapability.objects.filter(role__key=key, capability=capability).update(level=level)
    if role == "approver":
        RoleCapability.objects.filter(role__key=key, capability="approve_prod_change").update(
            level="assigned"
        )
    if role == "service_account":
        sa = accounts.create_service_account(admin, user, "action-ci")
        accounts.create_grant(admin, sa, Role.objects.get(key=key), world.a)
        return sa
    return user
