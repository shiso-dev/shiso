"""Changing a setting: only an impossible value is refused (decision 0173), and it is audited."""

from collections.abc import Callable
from typing import Any

from django.contrib.auth.base_user import AbstractBaseUser
from django.db import transaction

from base.audit import services as audit
from base.configuration.models import Setting, SettingValue
from base.configuration.values import settings_value

# A module that owns a setting with rules beyond its type (role codes that must exist) registers
# one check for the key; it raises ValueError saying what is wrong.
CHECKS: dict[str, Callable[[str], None]] = {}
# Pairs of times (this key, the key that overrules it): the first has no effect above the second.
OVERRULED: list[tuple[str, str]] = []


def register_check(key: str, check: Callable[[str], None]) -> None:
    CHECKS[key] = check


def register_overruled(key: str, by: str) -> None:
    """Warn on both settings while `key` is longer than `by`; nothing is refused."""
    OVERRULED.append((key, by))


def warning(setting: Setting) -> str:
    """What the screen says about the stored value: outside the suggested range, overruled."""
    texts = [setting.warning]
    for key, by in OVERRULED:
        if setting.key not in (key, by):
            continue
        value, limit = int(settings_value(key)), int(settings_value(by))
        if value <= limit:
            continue
        other = Setting.objects.get(key=by if setting.key == key else key).label
        texts.append(
            f'Longer than "{other}" ({limit}), so that one counts. '
            "Shorten this one or lengthen the other."
            if setting.key == key
            else f'Shorter than "{other}" ({value}), so this one counts for both.'
        )
    return " ".join(text for text in texts if text)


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
