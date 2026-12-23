"""Changing a setting: only an impossible value is refused (decision 0173), and it is audited."""

from collections.abc import Callable
from typing import Any

from django.contrib.auth.base_user import AbstractBaseUser
from django.db import transaction

from base.audit import services as audit
from base.configuration.models import Setting, SettingValue

# A module that owns a setting with rules beyond its type (role codes that must exist) registers
# one check for the key; it raises ValueError saying what is wrong.
CHECKS: dict[str, Callable[[str], None]] = {}


def register_check(key: str, check: Callable[[str], None]) -> None:
    CHECKS[key] = check


def check(setting: Setting, raw: str) -> None:
    """ValueError says why `raw` is impossible for `setting`; a merely unusual value passes."""
    if setting.key in CHECKS:  # first: it says more than the row's own limits
        CHECKS[setting.key](raw)
    setting.parse(setting.type, setting.floor, setting.ceiling, raw)


def change(actor: AbstractBaseUser, setting: Setting, raw: str) -> Setting:
    """Store `raw` (ValueError says why not) and write one `setting.changed` event. A value
    outside the suggested range is kept, and the event says so."""
    check(setting, raw)
    old = setting.current
    if raw == old:  # the form sends the value in use: saving it unchanged is not a choice
        return setting
    with transaction.atomic():
        setting.value = raw
        setting.save(update_fields=["value"])
        detail: dict[str, object] = {"key": setting.key, "old": old, "new": raw}
        if setting.outside_range(raw):
            detail["out_of_range"] = True
        audit.record(actor, "setting.changed", setting, detail=detail)
    return setting


def remove_own_values(sender: Any, instance: Any, using: str, **kwargs: Any) -> None:
    """A deleted record takes its own values with it, in the transaction that deletes it."""
    # shortcut: one query for each deleted record; one for all if such records go in thousands.
    SettingValue.objects.using(using).filter(
        model=sender._meta.label, record_id=str(instance.pk)
    ).delete()
