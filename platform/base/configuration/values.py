"""Reading a setting: `settings_value(key)`, the one way for every module; a setting that declares
levels is read for a record, `settings_value(key, record)`."""

import logging
import time
from collections.abc import Callable, Iterator
from typing import Any, NamedTuple

from django.db.models import Model

from base.configurable import (
    ENVIRONMENT,
    LEVELS,
    PROTECTS_SHISO,
    SERVER,
    Configurable,
    configurable_models,
)
from base.configuration.models import Setting, SettingValue

# shortcut: the cache is per process, so another worker sees a change after TTL seconds, at once
# in the process that wrote it; upgrade to a shared cache if workers must agree instantly.
TTL = 10.0
log = logging.getLogger(__name__)
Value = int | bool | str

# An environment can run on several servers, and only the module that owns a setting knows which
# one is meant. It registers one function for the key, which returns that server, or None while
# there is none.
SERVERS: dict[str, Callable[[Any], Any]] = {}


def register_server(key: str, server_of: Callable[[Any], Any]) -> None:
    SERVERS[key] = server_of


class UnknownSetting(KeyError):
    """No data file declares this key."""


class WrongRead(TypeError):
    """The setting cannot be read for this record, or not without one: a mistake in the module."""


class UnreadableValue(ValueError):
    """The stored value that counts for this record cannot be read; nothing is used in its place."""


class Place(NamedTuple):
    """The record a value stands on."""

    level: str
    record_id: str


class Explained(NamedTuple):
    """Texts as they are stored, so a value that cannot be read can still be shown and put right."""

    own: str | None  # the value on the record itself
    inherited: str  # what counts without it
    source: Place | None  # where `inherited` stands; None: the global value


class _Loaded(NamedTuple):
    at: float
    values: dict[str, Value]  # settings with one value for everybody
    levelled: dict[str, Setting]
    own: dict[str, dict[str, dict[str, str]]]  # key -> level -> record id -> stored text


_CACHE: _Loaded | None = None


def _typed(setting: Setting) -> Value:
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


def _own_values() -> dict[str, dict[str, dict[str, str]]]:
    level_of = {model._meta.label: model.settings_level for model in configurable_models()}
    own: dict[str, dict[str, dict[str, str]]] = {}
    rows = SettingValue.objects.filter(environment_type="")
    for key, model, record_id, raw in rows.values_list(
        "setting__key", "model", "record_id", "value"
    ):
        if model in level_of:  # else its module is not installed
            own.setdefault(key, {}).setdefault(level_of[model], {})[record_id] = raw
    return own


def _load() -> _Loaded:
    global _CACHE
    loaded = _CACHE
    if loaded is None or time.monotonic() - loaded.at > TTL:
        at, settings = time.monotonic(), list(Setting.objects.all())
        # A level on one that protects SHISO is refused when declared; one that got in otherwise
        # does not count.
        levelled = {s.key: s for s in settings if s.levels and s.key not in PROTECTS_SHISO}
        loaded = _CACHE = _Loaded(
            at,
            {s.key: _typed(s) for s in settings if s.key not in levelled},
            levelled,
            _own_values() if levelled else {},
        )
    return loaded


def _places(key: str, record: Any) -> dict[str, str]:
    """The record and those above it, by level, from the ids it already holds."""
    if not (isinstance(record, Model) and isinstance(record, Configurable)) or record.pk is None:
        raise WrongRead(f"{key} is read for a saved record with settings, not {type(record)}")
    places = {record.settings_level: str(record.pk)}
    for name in record.settings_parents:
        parent: Any = record._meta.get_field(name)
        places[parent.related_model.settings_level] = str(getattr(record, parent.attname))
    return places


def _server_of(key: str, environment: Any) -> str | None:
    if key not in SERVERS:
        raise WrongRead(f"{key}: no module registered which server is meant")
    server = SERVERS[key](environment)
    if server is None:
        return None
    if _places(key, server).keys() != {SERVER}:
        raise WrongRead(f"{key}: its server lookup returned {type(server)}, not a server")
    return str(server.pk)


def _standing(
    setting: Setting, own: dict[str, dict[str, str]], record: Any
) -> Iterator[tuple[Place | None, str]]:
    """Every stored value that stands for `record`, the one that counts first, the global last."""
    places = _places(setting.key, record)
    if not places.keys() & set(setting.levels):
        raise WrongRead(
            f"{setting.key} is read for a {' or '.join(setting.levels)}, "
            f"not for a {record.settings_level}"
        )
    for level in LEVELS:
        if level not in setting.levels or level not in own:
            continue
        record_id = places.get(level)
        if level == SERVER and record.settings_level == ENVIRONMENT:
            record_id = _server_of(setting.key, record)
        if record_id in own[level]:
            yield Place(level, str(record_id)), own[level][str(record_id)]
    yield None, setting.current


def _levelled(key: str, record: Any) -> tuple[Setting, Iterator[tuple[Place | None, str]]]:
    loaded = _load()
    if key in loaded.values:
        raise WrongRead(f"{key} has one value for everybody; read it without a record")
    if key not in loaded.levelled:
        raise UnknownSetting(key)
    setting = loaded.levelled[key]
    return setting, _standing(setting, loaded.own.get(key, {}), record)


def settings_value(key: str, record: Any = None) -> Value:
    """The typed value of `key`; an unknown key raises `UnknownSetting`. A setting with levels
    takes the record it is read for, and the nearest own value counts."""
    if record is None:
        loaded = _load()
        if key in loaded.levelled:
            levels = " or ".join(loaded.levelled[key].levels)
            raise WrongRead(f"{key} can differ by {levels}; read it with the record")
        try:
            return loaded.values[key]
        except KeyError:
            raise UnknownSetting(key) from None
    setting, standing = _levelled(key, record)
    place, raw = next(standing)
    try:
        return setting.parse(setting.type, setting.floor, setting.ceiling, raw)
    except ValueError as exc:
        where = f"on {place.level} {place.record_id}" if place else "for everybody"
        raise UnreadableValue(f"The value of {key} {where} {exc}") from None


def explain(key: str, record: Any) -> Explained:
    """The own value of `record`, what would count without it, and where that one stands."""
    _, standing = _levelled(key, record)
    place, raw = next(standing)
    own = None
    if place == (record.settings_level, str(record.pk)):
        own = raw
        place, raw = next(standing)
    return Explained(own, raw, place)
