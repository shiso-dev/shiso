"""Reading a setting: `settings_value(key)`, the one way for every module."""

import logging
import time

from base.configuration.models import Setting

# shortcut: the cache is per process, so another worker sees a change after TTL seconds, at once
# in the process that wrote it; upgrade to a shared cache if workers must agree instantly.
TTL = 10.0
log = logging.getLogger(__name__)
_CACHE: tuple[float, dict[str, int | bool | str]] | None = None


class UnknownSetting(KeyError):
    """No data file declares this key."""


def _typed(setting: Setting) -> int | bool | str:
    """One bad stored value breaks only its own setting: it is logged and the default applies."""
    try:
        return setting.typed()
    except ValueError as exc:
        log.warning("Setting %s holds a bad value (%s); its default applies", setting.key, exc)
        if setting.sensitive and setting.type == "bool":
            return False  # a security switch that cannot be read is off, whatever its default
        return Setting.parse(setting.type, setting.floor, setting.ceiling, setting.default)


def forget(**kwargs: object) -> None:
    global _CACHE
    _CACHE = None


def settings_value(key: str) -> int | bool | str:
    """The typed value of `key`; an unknown key raises `UnknownSetting`."""
    global _CACHE
    if _CACHE is None or time.monotonic() - _CACHE[0] > TTL:
        _CACHE = (time.monotonic(), {s.key: _typed(s) for s in Setting.objects.all()})
    try:
        return _CACHE[1][key]
    except KeyError:
        raise UnknownSetting(key) from None
