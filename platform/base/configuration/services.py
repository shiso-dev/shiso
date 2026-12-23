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
    setting.parse(raw)


def change(
    actor: AbstractBaseUser, setting: Setting, raw: str, environment_type: str = ""
) -> Setting:
    """Store `raw` for everybody (ValueError says why not) and write one `setting.changed` event.
    A value outside the suggested range is kept, and the event says so. A setting that differs by
    environment type is changed for one type; the values of the others stay."""
    if environment_type not in (setting.environment_types or [""]):
        raise ValueError(
            f"is for one environment type ({', '.join(setting.environment_types)})"
            if setting.environment_types
            else "does not differ by environment type"
        )
    with transaction.atomic():
        # All types stand in one column: read it again under a lock, or the last form saved would
        # put the other types back.
        setting.refresh_from_db(from_queryset=Setting.objects.select_for_update(no_key=True))
        check(setting, raw)
        old = setting.text(environment_type)
        if raw == old:  # the form sends the value in use: saving it unchanged is not a choice
            return setting
        if environment_type:
            setting.type_values[environment_type] = raw
        else:
            setting.value = raw
        setting.save(update_fields=["type_values" if environment_type else "value"])
        detail: dict[str, object] = {"key": setting.key, "old": old, "new": raw}
        if environment_type:
            detail["environment_type"] = environment_type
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


def remove_other_types(record: Any, environment_type: str, actor: AbstractBaseUser | None) -> None:
    """`record` is an environment that changed its type: the values it had for another type go, one
    `setting.own_removed` event each. Call it in the transaction of the change."""
    for row in (
        SettingValue.objects.filter(model=record._meta.label, record_id=str(record.pk))
        .exclude(environment_type__in=["", environment_type])
        .select_related("setting")
        .order_by("setting__key", "environment_type")
    ):
        audit.record(
            actor,
            "setting.own_removed",
            record,
            detail={
                "key": row.setting.key,
                "environment_type": row.environment_type,
                "old": row.value,
            },
        )
        row.delete()
