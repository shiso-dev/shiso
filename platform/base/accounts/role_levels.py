"""The administrator-configurable capability levels of the roles (decisions 0049, 0117, 0135)."""

from typing import Any

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from base.accounts import action_reasons, level_sets, services
from base.accounts.models import ADMINISTRATOR, Role, User
from base.audit import services as audit

__all__ = ["change_levels", "read_levels"]


def __getattr__(name: str) -> Any:  # the tables follow the loaded modules (level_sets)
    return getattr(level_sets, name)


def read_levels(role: Role) -> dict[str, str]:
    """Every capability of the role with its level (uses a prefetch when the caller made one)."""
    return {c.capability: c.level for c in role.capabilities.all()}


@audit.audit_denial("role.capability_changed", "accounts.role")
@transaction.atomic
def change_levels(actor: User, role: Role, levels: Any) -> dict[str, str]:
    if not services.is_administrator(actor):
        raise PermissionDenied(action_reasons.ROLE_PERMISSIONS)
    if role.key == ADMINISTRATOR:
        raise ValidationError({"levels": [action_reasons.ADMINISTRATOR_ROLE_FIXED]})
    if not isinstance(levels, dict) or not levels or not set(levels) <= level_sets.LEVELS.keys():
        raise ValidationError({"levels": ["Choose a permission the roles define."]})
    if any(
        not isinstance(level, str) or level not in level_sets.LEVELS[key]
        for key, level in levels.items()
    ):
        raise ValidationError({"levels": ["Unsupported permission level."]})
    rows = list(
        role.capabilities.select_for_update().filter(capability__in=levels).order_by("capability")
    )
    if len(rows) != len(levels):
        raise ValidationError({"levels": ["The role does not define this permission."]})
    for row in rows:
        before = row.level
        row.level = levels[row.capability]
        if row.level != before:
            row.save(update_fields=["level"])
            audit.record(
                actor,
                "role.capability_changed",
                role,
                detail={
                    "role": role.key,
                    "capability": row.capability,
                    "level_before": before,
                    "level_after": row.level,
                },
            )
    role.__dict__.pop("_prefetched_objects_cache", None)  # the levels just changed
    return read_levels(role)
