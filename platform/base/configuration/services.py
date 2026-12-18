"""Changing a setting: checked against its type, minimum and maximum, and audited."""

from django.contrib.auth.base_user import AbstractBaseUser
from django.db import transaction

from base.audit import services as audit
from base.configuration.models import Setting


def change(actor: AbstractBaseUser, setting: Setting, raw: str) -> Setting:
    """Store `raw` (ValueError says why not) and write one `setting.changed` event."""
    setting.parse(setting.type, setting.minimum, setting.maximum, raw)
    old = setting.default if setting.value is None else setting.value
    with transaction.atomic():
        setting.value = raw
        setting.save(update_fields=["value"])
        if raw != old:
            audit.record(
                actor,
                "setting.changed",
                setting,
                detail={"key": setting.key, "old": old, "new": raw},
            )
    return setting
