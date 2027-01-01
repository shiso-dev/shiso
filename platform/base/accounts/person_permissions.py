"""One person's permission differing from their role (decision 0135): read, set, clear."""

from typing import Any

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import BooleanField, ExpressionWrapper, Q
from django.utils import timezone

from base.accounts import action_reasons as reasons
from base.accounts import level_sets, permission_keys, services
from base.accounts.authority import (
    CAPABILITY_LEVELS,
    AuthorityContext,
    counts_without_view_projects,
)
from base.accounts.level_sets import SAME_CHOICE, choices
from base.accounts.models import Grant, PersonCapability, RoleCapability, User
from base.audit import services as audit

SAME_AS_ROLE = "Same as role"
NEEDS_VIEW = "Does not count without View projects."
# Hidden until its feature ships (0148); the stored level is kept and the API still sets it.


def capabilities() -> list[str]:
    return [c for c in level_sets.CAPABILITY_LABELS if c in level_sets.READ_BY_FEATURES]


def check_set_override(ctx: AuthorityContext, person: User) -> str | None:
    """Why `ctx` may not set this person's permissions, or None."""
    if not ctx.is_administrator:
        return reasons.ADMINISTRATOR
    if person.is_service_account:
        return reasons.OVERRIDE_SERVICE_ACCOUNT
    if person.is_archived:
        return reasons.OVERRIDE_ARCHIVED
    held = getattr(person, "holds_administrator", None)
    if held is None:
        row = services.with_administrator_flag(User.objects.filter(pk=person.pk)).get()
        held = row.holds_administrator  # type: ignore[attr-defined]
    if held:
        return reasons.OVERRIDE_ADMINISTRATOR
    return None


def permissions_of(person: User) -> list[dict[str, Any]]:
    """Each capability: the role level per live access line, the override, the effective level.

    With an administrator line that has not ended, usable yet or not, a stored level does not count
    on that line: `override` still names it and `differs` is False."""
    grants = list(
        Grant.objects.filter(user=person)
        .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=timezone.now()))
        .select_related("role")
        .annotate(
            fixed=ExpressionWrapper(services.UNSCOPED_ADMINISTRATOR, output_field=BooleanField())
        )
        .order_by("id")
    )
    overrides = dict(person.capability_overrides.values_list("capability", "level"))
    administrator = any(g.fixed for g in grants)
    role_levels = {
        (c.role_id, c.capability): c.level
        for c in RoleCapability.objects.filter(role_id__in={g.role_id for g in grants})
    }

    def held(g: Any, capability: str) -> str:
        """The line's level, as `authority.Reading` reads it."""
        role_level = role_levels.get((g.role_id, capability), "none")
        return role_level if g.fixed else overrides.get(capability) or role_level

    views = {g.pk: held(g, permission_keys.VIEW_INVENTORY) in CAPABILITY_LEVELS for g in grants}
    rows = []
    for capability in capabilities():
        override = overrides.get(capability)
        lines = []
        for g in grants:
            level = held(g, capability)
            lost = level != "none" and not views[g.pk]
            lost = lost and not counts_without_view_projects(capability, level)
            lines.append(
                {
                    "grant": g.pk,
                    "role": g.role.name,
                    "role_level": role_levels.get((g.role_id, capability), "none"),
                    "effective_level": "none" if lost else level,
                    **({"reason": NEEDS_VIEW} if lost else {}),
                }
            )
        rows.append(
            {
                "capability": capability,
                "label": level_sets.CAPABILITY_LABELS[capability],
                "help": level_sets.CAPABILITY_HELP[capability],
                "group": level_sets.GROUP_OF[capability],
                "override": override,
                "differs": override is not None and not administrator,
                "lines": lines,
                "choices": [
                    SAME_CHOICE,
                    *(
                        {
                            "value": v,
                            "label": label,
                            "description": level_sets.level_help(capability, v),
                        }
                        for v, label in choices(capability)
                    ),
                ],
            }
        )
    return rows


def _change(actor: User, person: User, capability: str, level: str | None) -> None:
    if reason := check_set_override(AuthorityContext.for_user(actor), person):
        raise (PermissionDenied if reason == reasons.ADMINISTRATOR else ValidationError)(reason)
    if capability not in level_sets.LEVELS:
        raise ValidationError({"capability": ["Choose a permission that exists."]})
    if level is not None and level not in level_sets.LEVELS[capability]:
        raise ValidationError({"level": ["Unsupported permission level."]})
    row = PersonCapability.objects.select_for_update().filter(user=person, capability=capability)
    before = row.values_list("level", flat=True).first()
    if before == level:
        return
    if level is None:
        row.delete()
    else:
        PersonCapability.objects.update_or_create(
            user=person, capability=capability, defaults={"level": level}
        )
    audit.record(
        actor,
        "person.permission_changed",
        person,
        detail={
            "username": person.username,
            "capability": capability,
            "level_before": before or SAME_AS_ROLE,
            "level_after": level or SAME_AS_ROLE,
        },
    )


@audit.audit_denial("person.permission_changed", "accounts.user")
@transaction.atomic
def set_override(actor: User, person: User, capability: str, level: str) -> None:
    _change(actor, person, capability, level)


@audit.audit_denial("person.permission_changed", "accounts.user")
@transaction.atomic
def clear_override(actor: User, person: User, capability: str) -> None:
    _change(actor, person, capability, None)
