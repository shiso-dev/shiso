"""Reading a setting: `settings_value(key)`, the one way for every module."""

import time

from base.configuration.models import Setting

# shortcut: the cache is per process, so another worker sees a change after TTL seconds, at once
# in the process that wrote it; upgrade to a shared cache if workers must agree instantly.
TTL = 10.0
_CACHE: tuple[float, dict[str, int | bool | str]] | None = None


class UnknownSetting(KeyError):
    """No data file declares this key."""


def forget(**kwargs: object) -> None:
    global _CACHE
    _CACHE = None


def settings_value(key: str) -> int | bool | str:
    """The typed value of `key`; an unknown key raises `UnknownSetting`."""
    global _CACHE
    if _CACHE is None or time.monotonic() - _CACHE[0] > TTL:
        _CACHE = (time.monotonic(), {s.key: s.typed() for s in Setting.objects.all()})
    try:
        return _CACHE[1][key]
    except KeyError:
        raise UnknownSetting(key) from None
