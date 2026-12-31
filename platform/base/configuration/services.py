"""Changing a setting, for everybody or on one record: only an impossible value is refused (decision
0173), and it is audited."""

from collections.abc import Callable
from typing import Any

from django.contrib.auth.base_user import AbstractBaseUser
from django.db import transaction

from base.audit import services as audit
from base.configurable import PROTECTS_SHISO, Configurable
from base.configuration.models import Setting, SettingValue
from base.configuration.values import explain, settings_value, type_of

# A module that owns a setting with rules beyond its type (role codes that must exist) registers
# one check for the key; it raises ValueError saying what is wrong. It gets the value and the record
# that is to have it, None for the value of everybody.
CHECKS: dict[str, Callable[[str, Any], None]] = {}
# Pairs of times (this key, the key that overrules it): the first has no effect above the second.
OVERRULED: list[tuple[str, str]] = []
# What a module has to say about its setting's stored value besides its range; "" says nothing.
WARNINGS: dict[str, Callable[[], str]] = {}


def register_check(key: str, check: Callable[[str, Any], None]) -> None:
    CHECKS[key] = check


def register_warning(key: str, say: Callable[[], str]) -> None:
    WARNINGS[key] = say


def register_overruled(key: str, by: str) -> None:
    """Warn on both settings while `key` is longer than `by`; nothing is refused."""
    if (key, by) not in OVERRULED:  # a module may start more than once in a process
        OVERRULED.append((key, by))


def warning(setting: Setting) -> str:
    """What the screen says about the stored value: outside the suggested range, overruled, or
    what its module says."""
    return " ".join(text for text in (setting.warning, other_warning(setting)) if text)


def other_warning(setting: Setting) -> str:
    """`warning` without the suggested range: what another setting, or the module, says."""
    texts = [WARNINGS.get(setting.key, lambda: "")()]
    for key, by in OVERRULED:
        if setting.key not in (key, by):
            continue
        value, limit = int(settings_value(key)), int(settings_value(by))
        if value <= limit:
            continue
        other = Setting.objects.get(key=by if setting.key == key else key).label
        texts.append(
            f'Longer than "{other}" ({limit}), so the other one counts. '
            "Shorten this one or lengthen the other."
            if setting.key == key
            else f'Shorter than "{other}" ({value}), so this one counts for both.'
        )
    return " ".join(text for text in texts if text)


def check(setting: Setting, raw: str, record: Any = None) -> None:
    """ValueError says why `raw` is impossible for `setting`, on `record` or for everybody; a merely
    unusual value passes."""
    if setting.key in CHECKS:  # first: it says more than the row's own limits
        CHECKS[setting.key](raw, record)
    setting.parse(raw)


def _check_type(setting: Setting, environment_type: str) -> None:
    if environment_type not in (setting.environment_types or [""]):
        raise ValueError(
            f"is for one environment type ({', '.join(setting.environment_types)})"
            if setting.environment_types
            else "does not differ by environment type"
        )


def _detail(
    setting: Setting, environment_type: str, old: str, new: str, **more: str | None
) -> dict[str, object]:
    detail: dict[str, object] = {"key": setting.key, "old": old, "new": new, **more}
    if environment_type:
        detail["environment_type"] = environment_type
    return detail


def change(
    actor: AbstractBaseUser,
    setting: Setting,
    raw: str | None,
    environment_type: str = "",
    *,
    deliberate: bool = False,
) -> Setting:
    """Store `raw` for everybody (ValueError says why not) and write one `setting.changed` event.
    A value outside the suggested range is kept, and the event says so. A setting that differs by
    environment type is changed for one type; the values of the others stay. None takes the chosen
    value away: the default counts again, also the one of a later release.

    A form that shows the value in use sends it back unchanged, and that is not a choice. One that
    shows an empty field until somebody chooses is `deliberate`: a value equal to the default is
    then kept, as on a record."""
    _check_type(setting, environment_type)
    with transaction.atomic():
        # All types stand in one column: read it again under a lock, or the last form saved would
        # put the other types back.
        setting.refresh_from_db(from_queryset=Setting.objects.select_for_update(no_key=True))
        old = setting.text(environment_type)
        if raw is None:
            if setting.chosen(environment_type) is None:
                return setting
        else:
            check(setting, raw)
            if raw == (setting.chosen(environment_type) if deliberate else old):
                return setting
        if not environment_type:
            setting.value = raw
        elif raw is None:
            del setting.type_values[environment_type]
        else:
            setting.type_values[environment_type] = raw
        setting.save(update_fields=["type_values" if environment_type else "value"])
        detail = _detail(setting, environment_type, old, setting.text(environment_type))
        if raw is not None and setting.outside_range(raw):
            detail["out_of_range"] = True
        audit.record(actor, "setting.changed", setting, detail=detail)
    return setting


def lock(record: Any) -> Any:
    """The record as it is stored now. Its delete, or its change of type, waits for this transaction
    or has happened: then `DoesNotExist`, or the new type."""
    return type(record)._base_manager.select_for_update(no_key=True).get(pk=record.pk)


def change_own(
    actor: AbstractBaseUser,
    setting: Setting,
    record: Any,
    raw: str | None,
    environment_type: str = "",
) -> None:
    """Give `record` a value of its own (ValueError says why not), or take it away with None or "",
    and write one `setting.own_changed` event on the record. A value equal to the one from above is
    kept: it is a choice. Who may do this is decided by the caller, as for `change`."""
    with transaction.atomic():
        setting.refresh_from_db()  # its limits and levels follow the release
        if setting.key in PROTECTS_SHISO or not setting.levels:
            raise ValueError("is the same for everybody")
        if (
            not isinstance(record, Configurable)
            or record.settings_level not in setting.levels
            or getattr(record, "pk", None) is None
        ):
            raise ValueError(f"is for a saved {' or '.join(setting.levels)}")
        _check_type(setting, environment_type)
        record = lock(record)
        if environment_type and type_of(record) not in ("", environment_type):
            raise ValueError(f"is for {environment_type}, and this is {type_of(record)}")
        place = {
            "setting": setting,
            "model": record._meta.label,
            "record_id": str(record.pk),
            "environment_type": environment_type,
        }
        row = SettingValue.objects.select_for_update().filter(**place).first()
        old, new = row.value if row else "", raw or ""
        if new == old:
            return
        if new:
            check(setting, new, record)
        if row is None:
            SettingValue.objects.create(**place, value=new)
        elif new:
            row.value = new
            row.save(update_fields=["value", "updated_at"])
        else:
            row.delete()
        inherited = explain(setting.key, record, environment_type, for_page=True).inherited
        detail = _detail(setting, environment_type, old, new, inherited=inherited)
        if new and setting.outside_range(new):
            detail["out_of_range"] = True
        audit.record(actor, "setting.own_changed", record, detail=detail)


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
