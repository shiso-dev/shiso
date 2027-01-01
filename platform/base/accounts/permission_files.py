"""Permissions, their levels and their headings, declared in module XML (decision 0167).

Each module lists `security/<module>_permissions.xml` in its manifest `data`. Three kinds of
record are read here (`shiso.permission_level`, `shiso.permission_group`, `shiso.permission`);
the data loader skips them (`data_files.ELSEWHERE`). They are kept in memory, never stored, like
screens and menus: the role form, the API enum names and the checks need them before any
database exists, and a module that is not loaded simply declares nothing. Only the grants stay
in the database, as grant rows (see the models) keyed by the permission's key.

This module imports nothing that needs configured settings: `settings.py` reads it for the API
enum names. Every refusal names `module/path.xml:line`.
"""

import ast
import os
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from functools import cache, cached_property, lru_cache
from typing import Any

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.core.signals import setting_changed
from django.dispatch import receiver
from lxml import etree

LEVEL, GROUP, PERMISSION = "shiso.permission_level", "shiso.permission_group", "shiso.permission"
MODELS = (LEVEL, GROUP, PERMISSION)
FIELDS = {
    LEVEL: {"key", "name", "help"},
    GROUP: {"name", "sequence"},
    PERMISSION: {
        "key",
        "name",
        "group",
        "sequence",
        "help",
        "levels",
        "shown",
        "all_help",
        "needs_view_projects",
    },
}
NONE = "none"  # every permission can be switched off; modules do not list it
# The level keys code compares with. The level records stay the only list: `build` refuses a
# module set that does not declare them.
ALL, ASSIGNED, REQUEST = "all", "assigned", "request"
CODE_LEVELS = (NONE, ALL, ASSIGNED)


class Error(ImproperlyConfigured):
    def __init__(self, el: etree._Element, message: str):
        super().__init__(f"{el.get('_src')}:{el.sourceline}: {message}")


@dataclass(frozen=True)
class Permission:
    key: str
    label: str
    group: str
    help: str
    levels: frozenset[str]
    shown: bool  # a built feature reads it (decision 0148); hidden ones stay stored and in the API
    all_help: str = ""  # the words of the level "All" where they differ from the level's own
    # Counts only on a line that also views projects: it opens something to read, which without
    # that would show to somebody who may not view any.
    needs_view_projects: bool = False


@dataclass(frozen=True)
class Catalogue:
    level_labels: dict[str, str]
    level_help: dict[str, str]
    permissions: dict[str, Permission]  # in heading order, then as declared

    @cached_property
    def tables(self) -> dict[str, Any]:
        groups: dict[str, dict[str, str]] = {}
        for p in self.permissions.values():
            groups.setdefault(p.group, {})[p.key] = p.label
        shown = {p.key for p in self.permissions.values() if p.shown}
        return {
            "LEVEL_LABELS": self.level_labels,
            "LEVEL_HELP": self.level_help,
            "GROUPS": groups,
            "CAPABILITY_HELP": {p.key: p.help for p in self.permissions.values()},
            "READ_BY_FEATURES": frozenset(shown),
            "SHOWN_GROUPS": {
                g: {c: label for c, label in caps.items() if c in shown}
                for g, caps in groups.items()
                if shown & caps.keys()
            },
            "CAPABILITY_LABELS": {p.key: p.label for p in self.permissions.values()},
            "GROUP_OF": {p.key: p.group for p in self.permissions.values()},
            "LEVELS": {p.key: p.levels for p in self.permissions.values()},
        }


@dataclass
class Raw:
    el: etree._Element
    module: str
    id: str
    values: dict[str, Any]
    fields: dict[str, etree._Element]


def parser() -> etree.XMLParser:
    return etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        dtd_validation=False,
        huge_tree=False,
        remove_comments=True,
        remove_pis=True,
    )


def records(el: etree._Element) -> Iterator[etree._Element]:
    for child in el:
        if child.tag == "data":
            yield from records(child)
        elif child.tag == "record" and child.get("model") in MODELS:
            yield child


def value(child: etree._Element, model: str, seen: set[str]) -> Any:
    name = child.get("name", "")
    if child.tag != "field" or name not in FIELDS[model] or name in seen:
        raise Error(child, f"unknown or repeated field {name!r} on {model}")
    seen.add(name)
    if "ref" in child.attrib:
        return child.get("ref")
    if "eval" in child.attrib:
        try:
            return ast.literal_eval(child.get("eval", ""))
        except (ValueError, SyntaxError):
            raise Error(child, "eval takes a plain literal only") from None
    return (child.text or "").strip()


def file_identity(path: str | os.PathLike[str]) -> tuple[str, int, int, int]:
    """The key of every cache of a file's content (decision 0162): a replaced file is read
    again, also when a copy kept the old time and size (nobody can set the change time). A
    missing file keys as zeros, so the reader meets and names the error itself."""
    try:
        stat = os.stat(path)
    except OSError:
        return str(path), 0, 0, 0
    return str(path), stat.st_mtime_ns, stat.st_size, stat.st_ctime_ns


@cache
def file_root(name: str, rel: str, identity: tuple[str, int, int, int]) -> etree._Element:
    """One data file read once per identity; `xml_views.clear()` empties it."""
    path = identity[0]
    root = etree.parse(path, parser()).getroot()
    for el in root.iter():
        el.set("_src", f"{name}/{rel}")
    return root


def collect(modules: Sequence[Any]) -> dict[str, list[Raw]]:
    """The records of these modules' data files, each file read once."""
    raw: dict[str, list[Raw]] = {model: [] for model in MODELS}
    for module in modules:
        for rel in module.manifest.get("data", ()):
            if not rel.endswith(".xml"):
                continue
            try:
                root = file_root(module.name, rel, file_identity(module.path / rel))
            except (etree.XMLSyntaxError, OSError):
                continue  # `data_files` and `xml_views` name a broken file
            for el in records(root):
                model, rid = el.get("model", ""), el.get("id", "")
                if not rid or "." in rid or set(el.attrib) - {"id", "model", "noupdate", "_src"}:
                    raise Error(el, "a record needs a plain id and a model; nothing else")
                seen: set[str] = set()
                values = {c.get("name", ""): value(c, model, seen) for c in el}
                raw[model].append(
                    Raw(el, module.name, rid, values, {c.get("name", ""): c for c in el})
                )
    return raw


def read(modules: Sequence[Any], *, whole: bool = True) -> Catalogue:
    """The catalogue of these modules, which must be in dependency order. `whole=False` skips the
    check that the code's levels are declared: a part of the module set may not declare them."""
    return build(collect(modules), whole)


def level_records(raw: dict[str, list[Raw]]) -> tuple[dict[str, str], dict[str, str]]:
    labels: dict[str, str] = {}
    helps: dict[str, str] = {}
    for r in raw[LEVEL]:
        key = need(r, "key")
        if key in labels:
            raise Error(r.el, f"duplicate level {key!r}")
        labels[key], helps[key] = need(r, "name"), str(r.values.get("help", ""))
    return labels, helps


def build(raw: dict[str, list[Raw]], whole: bool = True) -> Catalogue:
    labels, helps = level_records(raw)
    if whole:
        code_levels_declared(labels)
    groups: dict[tuple[str, str], tuple[int, str]] = {}
    names: set[str] = set()
    for r in raw[GROUP]:
        name = need(r, "name")
        if name in names or (r.module, r.id) in groups:
            raise Error(r.el, f"duplicate heading {name!r}")
        names.add(name)
        groups[r.module, r.id] = (int(r.values.get("sequence", 10)), name)
    permissions: dict[str, tuple[int, int, int, Permission]] = {}
    for n, r in enumerate(raw[PERMISSION]):
        key = need(r, "key")
        if key in permissions:
            raise Error(r.el, f"duplicate permission {key!r}")
        ref = need(r, "group", f"permission {key!r} needs a heading (field group)")
        owner, _, local = ref.rpartition(".")
        if (owner or r.module, local) not in groups:
            raise Error(r.el, f"heading {ref!r} is not declared")
        order, heading = groups[owner or r.module, local]
        levels = r.values.get("levels", [])
        if not isinstance(levels, list) or not all(isinstance(lv, str) for lv in levels):
            raise Error(r.fields["levels"], "levels takes a list of level keys")
        if unknown := [lv for lv in levels if lv not in labels]:
            raise Error(r.fields["levels"], f"permission {key!r}: unknown level {unknown[0]!r}")
        permissions[key] = (
            order,
            int(r.values.get("sequence", 10)),
            n,
            Permission(
                key=key,
                label=need(r, "name"),
                group=heading,
                help=str(r.values.get("help", "")),
                levels=frozenset({NONE, *levels}),
                shown=r.values.get("shown", False) is True,
                all_help=str(r.values.get("all_help", "")),
                needs_view_projects=r.values.get("needs_view_projects", False) is True,
            ),
        )
    ordered = sorted(permissions.values(), key=lambda t: t[:3])
    return Catalogue(labels, helps, {t[3].key: t[3] for t in ordered})


def need(r: Raw, name: str, message: str = "") -> str:
    if not r.values.get(name):
        raise Error(r.el, message or f"field {name!r} is needed")
    return str(r.values[name])


@lru_cache(maxsize=1)
def catalogue() -> Catalogue:
    return read(settings.SHISO_MODULES)


@receiver(setting_changed)
def reset(sender: object, setting: str, **kwargs: object) -> None:
    if setting == "SHISO_MODULES":
        catalogue.cache_clear()


def validate_key(key: str) -> None:
    """The validator of the stored `capability` columns: a key some loaded module declares."""
    if key not in catalogue().permissions:
        raise ValidationError(f"{key!r} is not a permission any module declares.")


def require(*keys: str) -> None:
    """Stop start-up when code compares with a permission key no loaded module declares."""
    if missing := [key for key in keys if key not in catalogue().permissions]:
        raise ImproperlyConfigured(
            f"the code needs permission {missing[0]!r}; no module declares it"
        )


def validate_level(level: str) -> None:
    """The validator of the stored `level` columns: a key a level record declares."""
    if level not in catalogue().level_labels:
        raise ValidationError(f"{level!r} is not a permission level any module declares.")


def code_levels_declared(labels: dict[str, str]) -> None:
    if missing := [key for key in CODE_LEVELS if key not in labels]:
        raise ImproperlyConfigured(f"the code needs level {missing[0]!r}; no module declares it")
