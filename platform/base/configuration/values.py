"""Reading a setting: `settings_value(key)`, the one way for every module; a setting that declares
levels is read for a record, `settings_value(key, record)`. One that differs by environment type is
read for one type: an environment has its own, for any other record the caller names it."""

import logging
import threading
import time
from collections.abc import Collection, Iterator
from typing import Any, NamedTuple

from django.db import connection, transaction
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
from base.tenancy.models import Environment

# shortcut: the cache is per process, so another worker sees a change after TTL seconds, at once
# in the process that wrote it; upgrade to a shared cache if workers must agree instantly.
TTL = 10.0
log = logging.getLogger(__name__)
Value = int | bool | str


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
    inherited: str | None  # what counts without it; None: a module's lookup failed
    source: Place | None  # where `inherited` stands; None: the global value


class _Loaded(NamedTuple):
    at: float
    values: dict[str, dict[str, Value]]  # without levels: key -> environment type ("": all)
    levelled: dict[str, Setting]
    # (key, environment type) -> level -> record id -> stored text, so that a value of one type is
    # never at hand when another is read; None: not read yet
    own: dict[tuple[str, str], dict[str, dict[str, str]]] | None


_CACHE: _Loaded | None = None
# A transaction that changed a setting reads its own change, and nobody else may: it has a cache of
# its own, with the changes (`_Change`) it was filled after.
_OWN_CACHE = threading.local()


def _types(setting: Setting) -> list[str]:
    """The environment types it has values for; `[""]` when one value counts for all. As with a
    level, a type on a setting that protects SHISO does not count."""
    if setting.key in PROTECTS_SHISO:
        return [""]
    return setting.environment_types or [""]


def _typed(setting: Setting, environment_type: str) -> Value:
    """One bad stored value breaks only its own setting: it is logged and the default applies."""
    try:
        return setting.parse(setting.text(environment_type))
    except ValueError as exc:
        log.warning("Setting %s holds a bad value (%s); its default applies", setting.key, exc)
        if setting.sensitive and setting.type == "bool":
            return False  # a security switch that cannot be read is off, whatever its default
        return setting.parse(setting.start(environment_type))


def forget() -> None:
    global _CACHE
    _CACHE = None
    _OWN_CACHE.filled = None


class _Change:
    """One saved change. Django holds it until its transaction (or savepoint) ends, however it ends,
    and calls it after a commit only: another thread may have stored the old value in between."""

    def __call__(self) -> None:
        forget()


def changed(using: str, **kwargs: object) -> None:
    """A setting or an own value was saved or deleted."""
    forget()
    transaction.on_commit(_Change(), using=using)


def _own_values() -> dict[tuple[str, str], dict[str, dict[str, str]]]:
    level_of = {model._meta.label: model.settings_level for model in configurable_models()}
    own: dict[tuple[str, str], dict[str, dict[str, str]]] = {}
    for key, environment_type, model, record_id, raw in SettingValue.objects.values_list(
        "setting__key", "environment_type", "model", "record_id", "value"
    ):
        if model in level_of:  # else its module is not installed
            levels = own.setdefault((key, environment_type), {})
            levels.setdefault(level_of[model], {})[record_id] = raw
    return own


def _read(with_own: bool) -> _Loaded:
    at, settings = time.monotonic(), list(Setting.objects.all())
    # A level on one that protects SHISO is refused when declared; one that got in otherwise does
    # not count.
    levelled = {s.key: s for s in settings if s.levels and s.key not in PROTECTS_SHISO}
    return _Loaded(
        at,
        {
            s.key: {kind: _typed(s, kind) for kind in _types(s)}
            for s in settings
            if s.key not in levelled
        },
        levelled,
        (_own_values() if levelled else {}) if with_own else None,
    )


def _load(with_own: bool = False) -> _Loaded:
    """Own values are read only once a setting with levels is: nearly every request reads settings,
    few need one of those. Both are then read again together, so neither is older than the other."""
    global _CACHE
    # The changes of this connection that are neither committed nor rolled back.
    open_changes = [run for _, run, *_ in connection.run_on_commit if isinstance(run, _Change)]
    if open_changes:
        after, loaded = getattr(_OWN_CACHE, "filled", None) or (None, None)
        if after != open_changes:
            loaded = None
    else:
        loaded = _CACHE
    if loaded is None or (with_own and loaded.own is None) or time.monotonic() - loaded.at > TTL:
        loaded = _read(with_own)
        if open_changes:
            _OWN_CACHE.filled = (open_changes, loaded)
        else:
            _CACHE = loaded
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
    server_of = Environment.setting_servers().get(key)
    if server_of is None:
        raise WrongRead(f"{key}: no module says which server is meant")
    server = server_of(environment)
    if server is None:
        return None
    if _places(key, server).keys() != {SERVER}:
        raise WrongRead(f"{key}: its server lookup returned {type(server)}, not a server")
    return str(server.pk)


def type_of(record: Any) -> str:
    """The environment type a record has itself; "" for every record but an environment."""
    if not isinstance(record, Configurable) or not record.settings_type:
        return ""
    return str(getattr(record, record.settings_type))


def _check_type(key: str, types: Collection[str], environment_type: str) -> None:
    if environment_type in types:
        return
    if "" in types:
        raise WrongRead(f"{key} does not differ by environment type")
    raise WrongRead(
        f"{key} differs by environment type ({' or '.join(types)}), "
        f"and is read for {environment_type or 'none'}"
    )


def _standing(
    setting: Setting, own: dict[str, dict[str, str]], record: Any, environment_type: str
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
    yield None, setting.text(environment_type)


def _levelled(
    key: str, record: Any, environment_type: str
) -> tuple[Setting, Iterator[tuple[Place | None, str]]]:
    loaded = _load(with_own=True)
    if key in loaded.values:
        raise WrongRead(f"{key} has one value for everybody; read it without a record")
    if key not in loaded.levelled:
        raise UnknownSetting(key)
    setting = loaded.levelled[key]
    if setting.environment_types:
        environment_type = environment_type or type_of(record)
    _check_type(key, _types(setting), environment_type)
    own = (loaded.own or {}).get((key, environment_type), {})
    return setting, _standing(setting, own, record, environment_type)


def settings_value(key: str, record: Any = None, environment_type: str = "") -> Value:
    """The typed value of `key`; an unknown key raises `UnknownSetting`. A setting with levels
    takes the record it is read for, and the nearest own value counts. A setting that differs by
    environment type takes the type too, except for an environment, which has one."""
    if record is None:
        loaded = _load()
        if key in loaded.levelled:
            levels = " or ".join(loaded.levelled[key].levels)
            raise WrongRead(f"{key} can differ by {levels}; read it with the record")
        if key not in loaded.values:
            raise UnknownSetting(key)
        by_type = loaded.values[key]
        _check_type(key, by_type, environment_type)
        return by_type[environment_type]
    if environment_type and type_of(record) not in ("", environment_type):
        raise WrongRead(f"{key} is read for {environment_type}, but this is {type_of(record)}")
    setting, standing = _levelled(key, record, environment_type)
    place, raw = next(standing)
    try:
        return setting.parse(raw)
    except ValueError as exc:
        where = f"on {place.level} {place.record_id}" if place else "for everybody"
        raise UnreadableValue(f"The value of {key} {where} {exc}") from None


def explain(
    key: str, record: Any, environment_type: str = "", *, for_page: bool = False
) -> Explained:
    """The own value of `record`, what would count without it, and where that one stands. An
    environment can be asked for another type than its own: what counts once it changes. A
    failing lookup raises, as it does for whoever uses the value, except `for_page`: a settings
    page goes on and says that what is inherited is unknown."""
    _, standing = _levelled(key, record, environment_type)
    own = None
    try:
        with transaction.atomic():  # a lookup's failed query must not spoil the transaction
            place, raw = next(standing)
            if place == (record.settings_level, str(record.pk)):
                own = raw
                place, raw = next(standing)
    except WrongRead:
        raise
    except Exception:  # a module's lookup
        if not for_page:
            raise
        log.exception("What %s inherits on this record cannot be told", key)
        return Explained(own, None, None)
    return Explained(own, raw, place)
