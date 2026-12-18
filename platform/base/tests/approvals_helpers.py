"""Helpers moved out of test_approvals.py (MOD1 part 4b)."""

from base.accounts import permission_keys
from base.accounts.models import Grant, Role, RoleCapability, User
from base.audit.models import AuditEvent

URL = "/api/v1/models/operations.operation/"


CAP = permission_keys.APPROVE_PROD_CHANGE


def grant(user: User, role: str, **scope) -> Grant:
    return Grant.objects.create(user=user, role=Role.objects.get(key=role), **scope)


def allow(role: str, level: str = "assigned") -> None:
    """Reconfigure what a role may do with the approve capability."""
    RoleCapability.objects.filter(role__key=role, capability=CAP).update(level=level)


def events(action: str):
    return AuditEvent.objects.filter(action=action)
