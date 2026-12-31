"""Screens, menus and actions from Odoo-shaped XML files (decision 0161).

Each module lists its XML files in the manifest `data` key. They are read at start into the same
declarations the engine uses (`ModelViews`, `Group`, `Item`); nothing is stored in the database.
Every refusal names `module/path.xml:line`. The tags and attributes are described in
`docs/design/xml-views.md`.
"""

import ast
import copy
import typing
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field, fields, replace
from functools import cached_property, lru_cache
from importlib import import_module
from pathlib import Path
from typing import Any

from django.apps import apps
from django.conf import settings
from django.core.exceptions import FieldDoesNotExist, ImproperlyConfigured
from django.db import models
from lxml import etree

from base.accounts import permission_files
from base.configurable import CLIENT, PROJECT, SERVER
from base.view_engine.declarations import (
    Action,
    Bulk,
    Button,
    Card,
    Chatter,
    Field,
    Filter,
    Filters,
    Form,
    Group,
    GroupBy,
    Header,
    Input,
    List,
    ModelViews,
    Node,
    SettingInput,
    SmartButton,
    Statusbar,
    Tab,
    Workspace,
)
from base.view_engine.domains import parse as parse_domain
from base.view_engine.looks import choice_labels, looks_of
from base.view_engine.menu import Group as MenuGroup
from base.view_engine.menu import Item

SRC = "_src"  # set on every parsed element: the file it came from, kept when an add-on moves it
ROOTS = ("list", "form", "search", "card", "workspace")
VIEW_MODES = ("card", "list", "workspace", "form")
POSITIONS = ("inside", "before", "after", "replace", "attributes")


@dataclass(frozen=True)
class Built:
    models: dict[str, ModelViews]
    groups: tuple[MenuGroup, ...]


# Reading files ---------------------------------------------------------------------------------


def make_parser() -> etree.XMLParser:
    """No entity resolution, no network, no DTD loading: a file cannot read other files."""
    return etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        dtd_validation=False,
        huge_tree=False,
        remove_comments=True,
        remove_pis=True,
    )


def where(el: etree._Element) -> str:
    return f"{el.get(SRC)}:{el.sourceline}"


def fail(el: etree._Element, message: str) -> ImproperlyConfigured:
    return ImproperlyConfigured(f"{where(el)}: {message}")


def fixed_order(modules: Sequence[Any]) -> list[Any]:
    """Dependencies first; among modules that are ready, by name (decision 0160)."""
    pending = {m.name: m for m in modules}
    ordered: list[Any] = []
    while pending:
        ready = sorted(
            n
            for n, m in pending.items()
            if set(m.manifest.get("depends", ())) & set(pending) == set()
        )
        if not ready:
            raise ImproperlyConfigured(f"Dependency cycle among modules: {', '.join(pending)}")
        for name in ready:
            ordered.append(pending.pop(name))
            break  # one at a time: a module that becomes ready may sort before the rest
    return ordered


def data_files(module: Any) -> Iterator[tuple[str, Path]]:
    for rel in module.manifest.get("data", ()):
        path = module.path / rel
        if not path.is_file():
            raise ImproperlyConfigured(f"Module {module.name}: data file {rel!r} does not exist")
        if rel.endswith(".xml"):
            yield rel, path


def parse(module: Any, rel: str, path: Path) -> etree._Element:
    try:
        root = etree.parse(str(path), make_parser()).getroot()
    except (etree.XMLSyntaxError, OSError) as exc:
        line = getattr(exc, "lineno", 0)
        raise ImproperlyConfigured(f"{module.name}/{rel}:{line}: {exc}") from exc
    for el in root.iter():
        if isinstance(el, etree._Entity):
            raise ImproperlyConfigured(f"{module.name}/{rel}:{el.sourceline}: entities are refused")
        el.set(SRC, f"{module.name}/{rel}")
    if root.tag != "odoo":
        raise fail(root, "the root tag must be <odoo>")
    return root


_PARSED: dict[tuple[str, tuple[str, int, int, int]], etree._Element] = {}


def parsed(module: Any, rel: str, path: Path) -> etree._Element:
    """`parse`, once per file identity (a Registry is built often); `clear()` empties it."""
    key = (module.name, permission_files.file_identity(path))
    if key not in _PARSED:
        _PARSED[key] = parse(module, rel, path)
    return _PARSED[key]


# Records -----------------------------------------------------------------------------------------


@dataclass
class Record:
    module: str
    id: str
    model: str
    el: etree._Element
    fields: dict[str, etree._Element]

    def text(self, name: str, default: str = "") -> str:
        field = self.fields.get(name)
        return (field.text or "").strip() if field is not None else default


@dataclass
class Menu:
    module: str
    id: str
    attrs: dict[str, str]
    el: etree._Element
    order: int


MODELS = ("ir.ui.view", "ir.actions.act_window", "ir.actions.client")
FIELDS = {
    "ir.ui.view": {"name", "model", "inherit_id", "arch"},
    "ir.actions.act_window": {
        "name",
        "res_model",
        "path",
        "view_mode",
        "context",
        "key",
        "opens_in",
    },
    "ir.actions.client": {"name", "tag", "path", "context"},
}
MENU_ATTRS = {"id", "name", "parent", "action", "sequence", "active", "groups", "web_icon"}


def records(root: etree._Element) -> Iterator[etree._Element]:
    for el in root:
        if el.tag == "data":
            if set(el.attrib) - {"noupdate", SRC}:
                raise fail(el, "<data> only takes noupdate")
            yield from records(el)
        elif el.tag in ("record", "menuitem"):
            yield el
        else:
            raise fail(el, f"unknown tag <{el.tag}> (expected record, menuitem or data)")


class Registry:
    """Every record of every module, in the fixed order, with ids resolved as in Odoo."""

    def __init__(self, modules: Sequence[Any]):
        self.modules = modules
        self.records: dict[tuple[str, str], Record] = {}
        self.views: list[Record] = []
        self.menus: dict[tuple[str, str], Menu] = {}
        self.overrides: list[Menu] = []
        for module in fixed_order(modules):
            for rel, path in data_files(module):
                for el in records(parsed(module, rel, path)):
                    if el.tag == "record" and el.get("model") and el.get("model") not in MODELS:
                        continue  # a record rule or a data record: the other loaders read it
                    self.add(module.name, el)

    @cached_property
    def permissions(self) -> permission_files.Catalogue:
        return permission_files.read(self.modules)

    @cached_property
    def settings_pages(self) -> tuple[tuple[str, str], ...]:
        from base.configuration.declarations import pages  # it imports this module

        return pages(self)

    def ref(self, module: str, ref: str, el: etree._Element) -> tuple[str, str]:
        key = tuple(ref.split(".", 1)) if "." in ref else (module, ref)
        if key not in self.records and key not in self.menus:
            raise fail(el, f"unknown id {ref!r}")
        return key

    def add(self, module: str, el: etree._Element) -> None:
        if el.tag == "menuitem":
            self.add_menu(module, el)
        else:
            self.add_record(module, el)

    def add_menu(self, module: str, el: etree._Element) -> None:
        unknown = set(el.attrib) - MENU_ATTRS - {SRC}
        if unknown:
            raise fail(el, f"unknown attribute {sorted(unknown)[0]!r} on <menuitem>")
        attrs = {k: v for k, v in el.attrib.items() if k != SRC}
        if "id" not in attrs:
            raise fail(el, "<menuitem> needs an id")
        from base.view_engine.widgets import icons

        if "web_icon" in attrs and attrs["web_icon"] not in icons():
            raise fail(el, f"menuitem {attrs['id']!r}: unknown web_icon {attrs['web_icon']!r}")
        owner, _, local = attrs["id"].rpartition(".")
        menu = Menu(owner or module, local, attrs, el, len(self.menus) + len(self.overrides))
        if owner and owner != module:  # `base.projects` in an add-on changes that menu
            self.overrides.append(menu)
        elif (menu.module, menu.id) in self.menus or (menu.module, menu.id) in self.records:
            raise fail(el, f"duplicate id {attrs['id']!r} in module {module}")
        else:
            self.menus[(menu.module, menu.id)] = menu

    def add_record(self, module: str, el: etree._Element) -> None:
        unknown = set(el.attrib) - {"id", "model", "noupdate", SRC}
        if unknown:
            raise fail(el, f"unknown attribute {sorted(unknown)[0]!r} on <record>")
        rid, model = el.get("id"), el.get("model")
        if not rid or model not in MODELS:
            raise fail(el, f"<record> needs an id and a model of {', '.join(MODELS)}")
        found: dict[str, etree._Element] = {}
        for child in el:
            if child.tag != "field" or child.get("name") not in FIELDS[model]:
                raise fail(child, f"unknown field {child.get('name')!r} on {model}")
            found[child.get("name", "")] = child
        record = Record(module, rid, model, el, found)
        if (module, rid) in self.records or (module, rid) in self.menus:
            raise fail(el, f"duplicate id {rid!r} in module {module}")
        self.records[(module, rid)] = record
        if model == "ir.ui.view":
            self.views.append(record)


# Inheritance -------------------------------------------------------------------------------------


def arch_of(record: Record) -> etree._Element:
    field = record.fields.get("arch")
    if field is None or len(field) != 1:
        raise fail(record.el, "a view needs an <arch> with one root tag")
    return field[0]


def locate(root: etree._Element, op: etree._Element) -> etree._Element:
    if op.tag == "xpath":
        expr = op.get("expr")
        if not expr or set(op.attrib) - {"expr", "position", SRC}:
            raise fail(op, "<xpath> takes expr and position only")
        try:
            hits = root.xpath(expr)
        except etree.XPathError as exc:
            raise fail(op, f"bad xpath {expr!r}: {exc}") from exc
    else:  # the shorthand: the first node with this tag and these attributes
        wanted = {k: v for k, v in op.attrib.items() if k not in ("position", SRC)}
        test = "".join(f"[@{k}=$a_{k}]" for k in wanted)
        hits = root.xpath(f"//{op.tag}{test}", **{f"a_{k}": v for k, v in wanted.items()})
        expr = f"{op.tag} {wanted}"
    hits = [h for h in hits if isinstance(h, etree._Element)]
    if not hits:
        raise fail(op, f"nothing matches {expr}")
    return hits[0]


def replace_target(op: etree._Element, target: etree._Element, children: list[Any]) -> None:
    parent = target.getparent()
    if parent is None:
        raise fail(op, "the root of a view cannot be replaced")
    for child in children:
        target.addprevious(child)
    parent.remove(target)


def set_attributes(target: etree._Element, children: list[Any]) -> None:
    for attribute in children:
        name = attribute.get("name")
        if attribute.tag != "attribute" or not name:
            raise fail(attribute, "expected <attribute name=...>")
        if attribute.text and attribute.text.strip():
            target.set(name, attribute.text.strip())
        else:
            target.attrib.pop(name, None)


def apply_op(root: etree._Element, op: etree._Element) -> None:
    target = locate(root, op)
    position = op.get("position", "inside")
    if position not in POSITIONS:
        raise fail(op, f"unknown position {position!r}")
    children = list(op)
    if position == "inside":
        for child in children:
            target.append(child)
    elif position == "before":
        for child in children:
            target.addprevious(child)
    elif position == "after":
        for child in children:
            target.addnext(child)
            target = child
    elif position == "replace":
        replace_target(op, target, children)
    else:
        set_attributes(target, children)


def inherited(registry: Registry) -> dict[tuple[str, str], etree._Element]:
    """Each primary view's arch after every add-on view that points at it."""
    primary: dict[tuple[str, str], etree._Element] = {}
    for record in registry.views:
        if "inherit_id" not in record.fields:
            primary[(record.module, record.id)] = copy.deepcopy(arch_of(record))
    for record in registry.views:
        field = record.fields.get("inherit_id")
        if field is None:
            continue
        key = registry.ref(record.module, field.get("ref") or "", field)
        if key not in primary:
            raise fail(field, f"inherit_id {field.get('ref')!r} is not a primary view")
        arch = copy.deepcopy(arch_of(record))  # apply_op moves the ops' children
        for op in list(arch) if arch.tag == "data" else [arch]:
            apply_op(primary[key], op)
    return primary


SETTINGS_TAB = "settings"  # the name of the last tab of a record with own values
SERVER_FIRST = "A server's own value counts first."


# Building nodes ----------------------------------------------------------------------------------


@dataclass
class Context:
    model: str
    list_fields: set[str]
    detail_fields: set[str]
    search_fields: tuple[str, ...]
    permissions: permission_files.Catalogue | None = None
    settings_pages: tuple[tuple[str, str], ...] = ()  # section and name, in the menu order
    in_form: bool = False
    seen: dict[str, str] = field(default_factory=dict)  # node key -> where it was first used


def convert(el: etree._Element, name: str, value: str, annotation: Any) -> Any:
    if annotation is str:
        return value
    if annotation is bool:
        if value not in ("0", "1", "true", "false", "True", "False"):
            raise fail(el, f"{name} must be 1 or 0, not {value!r}")
        return value in ("1", "true", "True")
    if annotation is int:
        return int(value)
    if typing.get_origin(annotation) is typing.Union or annotation == float | None:
        return float(value)
    if typing.get_origin(annotation) is tuple:
        return tuple(value.split())
    raise fail(el, f"attribute {name!r} cannot be written in XML")


def collect(
    el: etree._Element,
    cls: type,
    renames: dict[str, str],
    skip: Sequence[str] = (),
    ignore: Sequence[str] = (),
) -> dict[str, Any]:
    """The attributes of one tag as keyword arguments of its declaration class. `skip` names
    declaration fields the tag cannot set; `ignore` names attributes the caller reads itself."""
    hints = typing.get_type_hints(cls)
    set_by_engine = {"children", "visible", "source", "labels", "looks"}
    allowed = {f.name for f in fields(cls)} - {*set_by_engine, *skip}
    result: dict[str, Any] = {"source": where(el)} if "source" in hints else {}
    for name, value in el.attrib.items():
        if name == SRC or name in ignore:
            continue
        if name == "key":  # a node is identified by its name (decision 0161, point 15)
            raise fail(el, f"unknown attribute 'key' on <{el.tag}>; the name is the identity")
        if name == "states":  # one way to hide a node (decision 0169, point 7)
            raise fail(
                el, "'states' is not supported; use invisible=\"[(...)]\" over the status field"
            )
        if name == "invisible" and "visible" in {f.name for f in fields(cls)}:
            result["visible"] = invisible(el, value)
            continue
        target = renames.get(name, name)
        if target not in allowed:
            raise fail(el, f"unknown attribute {name!r} on <{el.tag}>")
        if target == "groups":
            check_groups(el, value)
        result[target] = convert(el, name, value, hints[target])
    return result


def check_groups(el: etree._Element, groups: str) -> None:
    """`groups` is a "who" of the access rows: `administrator` or `permission:level`."""
    from base.view_engine import access

    permission, _, level = groups.partition(":")
    if error := access.who_error(permission, level):
        raise fail(el, f"groups {groups!r}: {error}")


def invisible(el: etree._Element, text: str) -> list[Any]:
    """`invisible="[domain]"` hides a node when the domain matches; the engine's `visible` is the
    same domain negated. The parser is the one the record rules use (decision 0161, point 25)."""
    domain = listify(literal(el, text, list))
    negated = ["!", *domain]
    try:
        if parse_domain(negated) != ("!", parse_domain(domain)):
            raise ValueError("join several terms with '&' or '|'")
    except ValueError as exc:
        raise fail(el, f"invisible: {exc}") from exc
    return negated


def claim(el: etree._Element, ctx: Context, key: str) -> str:
    """Two nodes of one view cannot share a name: the key is the name."""
    if key in ctx.seen:
        raise fail(el, f"duplicate name {key!r} in this view; first used at {ctx.seen[key]}")
    ctx.seen[key] = where(el)
    return key


def literal(el: etree._Element, text: str, kind: type) -> Any:
    try:
        value = ast.literal_eval(text)
    except (ValueError, SyntaxError) as exc:
        raise fail(el, f"{text!r} is not a plain {kind.__name__}") from exc
    if not isinstance(value, kind):
        raise fail(el, f"{text!r} must be a {kind.__name__}")
    return value


def listify(value: Any) -> Any:
    return [listify(v) for v in value] if isinstance(value, (list, tuple)) else value


def notebook_nodes(el: etree._Element, ctx: Context) -> Iterator[Node]:
    if set(el.attrib) - {SRC}:
        raise fail(el, "<notebook> takes no attributes")
    for page in el:
        if page.tag != "page":
            raise fail(page, f"unknown tag <{page.tag}> in <notebook> (expected page)")
        yield from nodes(page, ctx)


def container_node(el: etree._Element, ctx: Context) -> Node:
    cls = {"group": Group, "header": Header, "page": Tab}[str(el.tag)]
    attrs = collect(el, cls, {"name": "key", "string": "label"})
    children = tuple(n for child in el for n in nodes(child, ctx))
    return cls(key=claim(el, ctx, attrs.pop("key", el.tag)), children=children, **attrs)


def button_node(el: etree._Element, ctx: Context) -> Button:
    attrs = collect(el, Button, {"name": "action", "string": "label", "class": "kind"})
    if "action" not in attrs:
        raise fail(el, "<button> needs a name")
    kind = str(attrs.pop("kind", "btn-secondary"))
    if not kind.startswith("btn-"):
        raise fail(el, f"class must be btn-primary, btn-secondary or btn-menu, not {kind!r}")
    # Odoo's way to change a button's look with the record: one button per look, each hidden by
    # its own `invisible`; only the first one is named by the action.
    key = attrs["action"]
    if key in ctx.seen and "visible" in attrs:
        key = f"{key}:{kind[4:]}"
    return Button(key=claim(el, ctx, key), kind=kind[4:], **attrs)


def smart_button_node(el: etree._Element, ctx: Context) -> SmartButton:
    attrs = collect(el, SmartButton, {"name": "action", "string": "label"})
    if "action" not in attrs:
        raise fail(el, "<smart_button> needs a name")
    return SmartButton(key=claim(el, ctx, attrs["action"]), **attrs)


def chatter_node(el: etree._Element, ctx: Context) -> Chatter:
    parent = el.getparent()
    if len(el) or set(el.attrib) - {SRC, "invisible"}:
        raise fail(el, "<chatter/> takes no attribute but invisible, and no children")
    if parent is None or parent.tag != "form":
        raise fail(el, "<chatter/> is a child of <form>")
    hidden = el.get("invisible")
    visible = None if hidden is None else invisible(el, hidden)
    return Chatter(key=claim(el, ctx, "chatter"), visible=visible, source=where(el))


def permission_nodes(el: etree._Element, ctx: Context) -> Iterator[Node]:
    """`<permissions/>`: one group per heading, in heading order, with one input per shown
    permission some loaded module declares (decision 0167)."""
    if len(el) or set(el.attrib) - {SRC} or ctx.permissions is None:
        raise fail(el, "<permissions/> takes no attributes or children, and only in a form")
    headings: dict[str, list[permission_files.Permission]] = {}
    for permission in ctx.permissions.permissions.values():
        if permission.shown:
            headings.setdefault(permission.group, []).append(permission)
    for n, (heading, shown) in enumerate(headings.items()):
        inputs = []
        for p in shown:
            if p.key not in ctx.detail_fields:
                raise fail(el, f"model {ctx.model} has no field {p.key!r} here")
            inputs.append(Input(key=claim(el, ctx, p.key), field=p.key, label=p.label, help=p.help))
        yield Group(key=claim(el, ctx, f"levels.{n}"), label=heading, children=tuple(inputs))


def setting_nodes(el: etree._Element, ctx: Context) -> Iterator[Node]:
    """`<settings/>`: the record's own value of every setting of its level, one group per page of
    Settings, with a group per heading where the form has two or more of one page."""
    # it reads the data files through this module
    from base.configuration import declarations as settings_files
    from base.configuration.record_settings import field_name

    level = getattr(apps.get_model(ctx.model), "settings_level", "")
    if len(el) or set(el.attrib) - {SRC} or not level:
        raise fail(el, "<settings/> takes nothing, and only in the form of a model with own values")
    sections: dict[str, dict[str, list[Node]]] = {}
    for setting in sorted(settings_files.installed().values(), key=lambda s: (s.sequence, s.key)):
        if level not in setting.levels or setting.environment_types:
            continue
        name = field_name(setting.key)
        if name not in ctx.detail_fields:
            raise fail(el, f"model {ctx.model} has no field {name!r} here")
        note = SERVER_FIRST if SERVER in setting.levels and level in (CLIENT, PROJECT) else ""
        help_text = f"{setting.help} {note}".rstrip()
        sections.setdefault(setting.section, {}).setdefault(setting.heading, []).append(
            SettingInput(
                key=claim(el, ctx, name),
                field=name,
                label=setting.label,
                help=help_text,
                setting={"key": setting.key, "note": note},
            )
        )
    for section, page in ctx.settings_pages:
        if not (headings := sections.get(section)):
            continue
        children: tuple[Node, ...] = tuple(n for group in headings.values() for n in group)
        if len(headings) > 1:
            children = tuple(
                Group(
                    key=claim(el, ctx, f"settings.{section}.{n}"),
                    label=heading,
                    children=tuple(group),
                )
                for n, (heading, group) in enumerate(headings.items())
            )
        yield Group(key=claim(el, ctx, f"settings.{section}"), label=page, children=children)


def nodes(el: etree._Element, ctx: Context) -> Iterator[Node]:
    from base.view_engine.widgets import field_widgets, view_widgets

    tag = el.tag
    if tag == "permissions" and ctx.in_form:
        yield from permission_nodes(el, ctx)
    elif tag == "settings" and ctx.in_form:
        yield from setting_nodes(el, ctx)
    elif tag == "notebook":
        yield from notebook_nodes(el, ctx)
    elif tag in ("group", "header", "page"):
        yield container_node(el, ctx)
    elif tag == "field":
        yield field_node(el, ctx, field_widgets() | view_widgets())
    elif tag == "button" and ctx.in_form:
        yield button_node(el, ctx)
    elif tag == "smart_button" and ctx.in_form:
        yield smart_button_node(el, ctx)
    elif tag == "chatter" and ctx.in_form:
        yield chatter_node(el, ctx)
    else:
        raise fail(el, f"unknown tag <{tag}>")


def field_node(el: etree._Element, ctx: Context, widgets: frozenset[str]) -> Field:
    readonly, optional = el.get("readonly"), el.get("optional")
    if (readonly is not None and not ctx.in_form) or optional not in (None, "hide"):
        raise fail(el, "readonly belongs to form fields; optional must be 'hide'")
    statusbar = el.get("widget") == "statusbar"
    cls = Input if ctx.in_form and readonly not in ("1", "true", "True") else Field
    cls = Statusbar if statusbar else cls
    attrs = collect(
        el,
        cls,
        {"name": "field", "string": "label", "statusbar_visible": "stages"},
        ignore=("readonly", "optional"),
    )
    if statusbar:
        attrs["widget"] = "status"  # the engine's name for the widget
    if "field" not in attrs:
        raise fail(el, "<field> needs a name")
    allowed = ctx.detail_fields if ctx.in_form else ctx.list_fields
    if attrs["field"] not in allowed:
        raise fail(el, f"model {ctx.model} has no field {attrs['field']!r} here")
    if attrs.get("widget", "text") not in widgets:
        raise fail(el, f"unknown widget {attrs['widget']!r}")
    name = attrs["field"]
    if "widget" not in attrs and isinstance(model_field(ctx.model, name), models.DateTimeField):
        attrs["widget"] = "time"
    # Two related lists of one record both read its id: the list they show tells them apart.
    key = f"{name}.{el.get('route', '').strip('/')}" if el.get("target_filter") else name
    return cls(
        key=claim(el, ctx, key),
        optional=optional == "hide",
        labels=choice_labels(ctx.model, name),
        looks=looks_of(ctx.model, name),
        **attrs,
    )


def model_field(model: str, name: str) -> Any:
    try:
        return apps.get_model(model)._meta.get_field(name)
    except FieldDoesNotExist:  # an annotation of the list
        return None


def search_view(
    el: etree._Element, ctx: Context
) -> tuple[tuple[str, ...], tuple[GroupBy, ...], Filters]:
    attrs = collect(el, Filters, {"name": "key", "string": "label"})
    if "key" not in attrs:
        raise fail(el, "<search> needs a name")
    search: list[str] = []
    group_by: list[GroupBy] = []
    filters: list[Filter] = []
    group = 0
    for child in el:
        if child.tag == "field":
            if set(child.attrib) - {"name", SRC}:
                raise fail(child, "a <field> of a search view only takes name")
            name = child.get("name", "")
            if name not in ctx.search_fields:
                raise fail(child, f"{name!r} is not a search field of {ctx.model}")
            search.append(name)
        elif child.tag == "filter":
            filters_or_group(child, ctx, group_by, filters, group)
        elif child.tag == "separator":
            if set(child.attrib) - {SRC} or len(child):
                raise fail(child, "a <separator/> takes nothing")
            group += 1
        else:
            raise fail(child, f"unknown tag <{child.tag}> in <search>")
    return tuple(search), tuple(group_by), Filters(children=tuple(filters), **attrs)


def empty_label(model: str, name: str, label: str, labels: dict[str, str]) -> dict[str, str]:
    """A field that may be blank gets the group label "No <field label>" for its empty value."""
    try:
        blank = apps.get_model(model)._meta.get_field(name).blank
    except FieldDoesNotExist:
        return labels
    return {"": f"No {label.lower()}", **labels} if blank and "" not in labels else labels


def filters_or_group(
    el: etree._Element,
    ctx: Context,
    group_by: list[GroupBy],
    filters: list[Filter],
    group: int,
) -> None:
    name = el.get("name")
    if not name:
        raise fail(el, "<filter> needs a name")
    if "context" in el.attrib:
        context = literal(el, el.get("context", ""), dict)
        if set(context) != {"group_by"}:
            raise fail(el, "context only takes group_by")
        attrs = collect(el, GroupBy, {"name": "key", "string": "label", "context": "field"})
        for child in el:
            raise fail(child, f"unknown tag <{child.tag}> in <filter>; labels come from the model")
        attrs.update(
            field=context["group_by"], labels=choice_labels(ctx.model, context["group_by"])
        )
        if not attrs.get("label_field"):
            attrs["labels"] = empty_label(
                ctx.model, attrs["field"], attrs["label"], attrs["labels"]
            )
        if attrs["field"] not in ctx.list_fields:
            raise fail(el, f"model {ctx.model} has no field {attrs['field']!r}")
        group_by.append(GroupBy(**attrs))
    else:
        attrs = collect(
            el, Filter, {"name": "key", "string": "label"}, skip=("group",), ignore=("domain",)
        )
        text = el.get("domain")
        if text is None:
            raise fail(el, "a filter needs a domain or a group_by context")
        filters.append(Filter(domain=listify(literal(el, text, list)), group=group, **attrs))


def workspace_view(el: etree._Element) -> Workspace:
    """The `<group_icon>` children are the pane's groups, in order; the icon is optional."""
    attrs = collect(el, Workspace, {}, ("group_icons", "groups"))
    if missing := {"model", "parent_filter", "group_by"} - set(attrs):
        raise fail(el, f"<workspace> needs {sorted(missing)[0]}")
    groups, icons = [], {}
    for child in el:
        if child.tag != "group_icon" or set(child.attrib) - {"value", "icon", SRC}:
            raise fail(child, "expected <group_icon value=... icon=.../>")
        groups.append(child.get("value", ""))
        if child.get("icon"):
            icons[child.get("value", "")] = child.get("icon", "")
    return Workspace(groups=tuple(groups), group_icons=icons, **attrs)


# Models ------------------------------------------------------------------------------------------


ACTION_VIEWS = {"list": "list", "form": "create", "adopt": "adopt"}  # view_mode -> Action.view


def action_view(record: Record) -> str:
    mode = record.text("view_mode", "list")
    if mode not in ACTION_VIEWS:
        raise fail(
            record.el, "a button action opens one list, one form or the adoption dialog (view_mode)"
        )
    return ACTION_VIEWS[mode]


def verbs(api: Any) -> tuple[str, ...]:
    from base.view_engine.model_api import _writes

    writes = _writes(api)
    return (
        *(("edit",) if "patch" in writes or "put" in writes else ()),
        *(("delete",) if "delete" in writes else ()),
        *(a.key for a in api.actions if a.detail),
    )


def bulk_action(header: etree._Element) -> Bulk:
    """`<list><header><button name=... string=... groups=.../></header>`: the list's one action
    for the selected rows."""
    buttons = list(header)
    if set(header.attrib) - {SRC} or len(buttons) != 1 or buttons[0].tag != "button":
        raise fail(header, "a list <header> holds one <button>, the bulk action")
    attrs = collect(buttons[0], Bulk, {"name": "key", "string": "label"})
    if not {"key", "label"} <= set(attrs):
        raise fail(buttons[0], "the bulk <button> needs a name and a string")
    return Bulk(**attrs)


def list_and_form(
    views: dict[str, etree._Element], ctx: Context
) -> tuple[dict[str, Any], tuple[Node, ...], dict[str, Any], tuple[Node, ...]]:
    """The attributes and child nodes of the list and of the form."""
    list_el, form_el = views["list"], views["form"]
    list_attrs = collect(
        list_el,
        List,
        {"name": "key", "string": "label"},
        ("search", "group_by", "bulk"),
    )
    header = list_el.find("header")
    if header is not None:
        list_attrs["bulk"] = bulk_action(header)
    ctx.in_form = False
    ctx.seen = {}
    list_children = tuple(n for child in list_el if child is not header for n in nodes(child, ctx))
    ctx.in_form = True
    ctx.seen = {}
    form_attrs = collect(form_el, Form, {"name": "key", "string": "label"})
    for root, attrs in ((list_el, list_attrs), (form_el, form_attrs)):
        if "key" not in attrs:
            raise fail(root, f"<{root.tag}> needs a name")
    form_children = tuple(n for child in form_el for n in nodes(child, ctx))
    return list_attrs, list_children, form_attrs, last_parts(form_children)


def last_parts(children: tuple[Node, ...]) -> tuple[Node, ...]:
    """The tab Settings behind the other tabs and the chatter at the end, whatever an add-on
    appended to the form after them. A level without any setting has no tab."""
    own = [n for n in children if n.key == SETTINGS_TAB and isinstance(n, Group) and n.children]
    rest = [n for n in children if n.key != SETTINGS_TAB]
    after_tabs = max((i + 1 for i, n in enumerate(rest) if isinstance(n, Tab)), default=len(rest))
    rest[after_tabs:after_tabs] = own
    return tuple(sorted(rest, key=lambda n: isinstance(n, Chatter)))


def window_of(model: str, rec: Registry, first: etree._Element) -> Record:
    """The one window action of the model, which names its route and view modes."""
    windows = [
        r
        for r in rec.records.values()
        if r.model == "ir.actions.act_window"
        and r.text("res_model") == model
        and "key" not in r.fields
    ]
    if len(windows) != 1:
        raise fail(first, f"model {model} needs exactly one window action, found {len(windows)}")
    window = windows[0]
    if not window.text("path").startswith("/"):
        raise fail(window.el, "a window action needs a path such as /clients")
    for mode in view_mode_of(window):
        if mode not in VIEW_MODES:
            raise fail(window.el, f"unknown view_mode {mode!r}")
    return window


def view_mode_of(window: Record) -> tuple[str, ...]:
    return tuple(mode.strip() for mode in window.text("view_mode", "list,form").split(","))


def check_view_mode(window: Record, views: dict[str, etree._Element]) -> tuple[str, ...]:
    """The views the window offers, in order; each must exist (list and form always do)."""
    modes = view_mode_of(window)
    for mode in modes:
        if mode in ("card", "workspace") and mode not in views:
            raise fail(window.el, f"view_mode names {mode!r}, but the model has no {mode} view")
    return modes


def actions_of(
    form_children: Sequence[Node], workspace: Workspace | None, rec: Registry
) -> tuple[Action, ...]:
    """The actions that the buttons of the form and the link of the workspace open (a name with
    no action is a model verb)."""
    named = []
    for node in walk(form_children):
        if isinstance(node, (Button, SmartButton)) and node.action not in named:
            named.append(node.action)
    if workspace and workspace.more_action and workspace.more_action not in named:
        named.append(workspace.more_action)
    actions = []
    for key in named:
        record = next(
            (
                r
                for r in rec.records.values()
                if r.model == "ir.actions.act_window" and r.text("key") == key
            ),
            None,
        )
        if record is None:
            continue  # a verb of the model API (edit, delete, ...)
        context = literal(record.el, record.text("context", "{}"), dict)
        actions.append(
            Action(
                key=key,
                model=record.text("res_model"),
                route=record.text("path"),
                view=action_view(record),
                parameters={str(k): str(v) for k, v in context.items()},
            )
        )
    return tuple(actions)


def model_views(model: str, views: dict[str, etree._Element], rec: Registry) -> ModelViews:
    from base.view_engine.registry import VIEWSETS

    first = next(iter(views.values()))
    viewset = VIEWSETS.get(model)
    if viewset is None or getattr(viewset, "api", None) is None:
        raise fail(first, f"model {model!r} has no model API")
    api = viewset.api
    ctx = Context(
        model,
        set(api.list_serializer().fields),
        set(api.detail_serializer().fields),
        tuple(api.search_fields),
        rec.permissions,
        rec.settings_pages,
    )
    missing = [t for t in ("list", "form", "search") if t not in views]
    if missing:
        raise fail(first, f"model {model} has no {missing[0]} view")
    search, group_by, filters = search_view(views["search"], ctx)
    list_attrs, list_children, form_attrs, form_children = list_and_form(views, ctx)
    window = window_of(model, rec, first)
    card = views.get("card")
    workspace = workspace_view(views["workspace"]) if "workspace" in views else None
    actions = actions_of(form_children, workspace, rec)
    return ModelViews(
        model=model,
        label=window.text("name"),
        endpoint=f"/api/v1/models/{api.slug}/",
        route=window.text("path"),
        view=viewset,
        list_serializer=api.list_serializer,
        detail_serializer=api.detail_serializer,
        list=List(search=search, group_by=group_by, children=list_children, **list_attrs),
        form=Form(children=form_children, **form_attrs),
        filters=filters,
        actions=actions,
        verbs=verbs(api),
        card=card_of(model, card) if card is not None else None,
        view_mode=check_view_mode(window, views),
        workspace=workspace,
        opens_in=window.text("opens_in"),
    )


def card_of(model: str, el: etree._Element) -> Card:
    attrs = collect(el, Card, {})
    looks = looks_of(model, attrs.get("statuses", "")) | looks_of(model, attrs.get("tag", ""))
    return Card(looks=looks, **attrs)


def walk(children: Sequence[Node]) -> Iterator[Node]:
    for node in children:
        yield node
        yield from walk(getattr(node, "children", ()))


# Menus -------------------------------------------------------------------------------------------


def menu_ref(menu: Menu, name: str) -> tuple[str, str] | None:
    ref = menu.attrs.get(name)
    if ref is None:
        return None
    key = tuple(ref.split(".", 1)) if "." in ref else (menu.module, ref)
    return key  # type: ignore[return-value]


def menu_active(menu: Menu) -> bool:
    value = menu.attrs.get("active", "True")
    if value not in ("True", "False", "1", "0", "true", "false"):
        raise fail(menu.el, f"active must be True or False, not {value!r}")
    return value in ("True", "1", "true")


def menu_sequence(menu: Menu) -> tuple[int, int]:
    try:
        return int(menu.attrs.get("sequence", "10")), menu.order
    except ValueError as exc:
        raise fail(menu.el, "sequence must be a whole number") from exc


def menu_action(rec: Registry, menu: Menu) -> Record:
    key = menu_ref(menu, "action")
    action = rec.records.get(key) if key else None
    if action is None or action.model not in ("ir.actions.act_window", "ir.actions.client"):
        raise fail(menu.el, f"menuitem {menu.id!r}: unknown action {menu.attrs.get('action')!r}")
    return action


def merged_menus(rec: Registry) -> dict[tuple[str, str], Menu]:
    """The menus with the changes that add-ons make to other modules' menus."""
    menus = dict(rec.menus)
    for change in rec.overrides:
        target = menus.get((change.module, change.id))
        if target is None:
            raise fail(change.el, f"unknown menu {change.module}.{change.id}")
        target.attrs.update({k: v for k, v in change.attrs.items() if k != "id"})
    return menus


def check_menu_references(rec: Registry, menus: dict[tuple[str, str], Menu]) -> None:
    """Every parent and action must exist, active or not. A submenu without an action is a
    heading: it sits directly under a top-level menu, and is not drawn while no module puts an
    entry under it."""
    for menu in menus.values():
        parent = menu_ref(menu, "parent")
        if parent is not None and parent not in menus:
            raise fail(menu.el, f"menuitem {menu.id!r}: unknown parent {menu.attrs['parent']!r}")
        if "action" in menu.attrs:
            menu_action(rec, menu)
        elif parent is not None and menu_ref(menus[parent], "parent") is not None:
            raise fail(
                menu.el, f"menuitem {menu.id!r}: a heading belongs directly under a top-level menu"
            )


def hidden_routes(rec: Registry, menus: dict[tuple[str, str], Menu], menu: Menu) -> list[str]:
    """The routes of the inactive submenus of an item: its own list opens them."""
    children = [m for m in menus.values() if menu_ref(m, "parent") == (menu.module, menu.id)]
    hidden = [menu_action(rec, child).text("path") for child in sorted(children, key=menu_sequence)]
    for child in children:
        if menu_active(child):
            raise fail(child.el, "a submenu of an item must have active=False")
    return hidden


def client_item(menu: Menu, action: Record) -> Item:
    from base.view_engine import access

    groups = menu.attrs.get("groups", "")
    permission, _, level = groups.partition(":")
    if error := access.who_error(permission, level):
        raise fail(menu.el, f"menuitem {menu.id!r}: groups: {error}")
    context = literal(action.el, action.text("context", "{}"), dict)
    return Item(
        f"{menu.module}.{menu.id}",
        menu.attrs.get("name", ""),
        action.text("path"),
        tag=action.text("tag"),
        parameters=tuple((str(k), str(v)) for k, v in context.items()),
        groups=groups,
        icon=menu.attrs.get("web_icon", ""),
    )


def model_item(menu: Menu, action: Record, hidden: list[str]) -> Item:
    if "groups" in menu.attrs:
        raise fail(
            menu.el,
            f"menuitem {menu.id!r}: groups is for an action with no model; the access rows "
            f"of {action.text('res_model')} already decide who sees this item",
        )
    model = action.text("res_model")
    return Item(
        f"{menu.module}.{menu.id}",
        menu.attrs.get("name", ""),
        action.text("path"),
        model=model,
        child_routes=tuple(hidden),
        icon=menu.attrs.get("web_icon", ""),
    )


def menu_item(rec: Registry, menus: dict[tuple[str, str], Menu], menu: Menu) -> Item:
    action = menu_action(rec, menu)
    hidden = hidden_routes(rec, menus, menu)
    if action.model == "ir.actions.client":
        return client_item(menu, action)
    return model_item(menu, action, hidden)


def shown_under(menus: dict[tuple[str, str], Menu], parent: Menu) -> list[Menu]:
    key = (parent.module, parent.id)
    return [
        m
        for m in sorted(menus.values(), key=menu_sequence)
        if menu_ref(m, "parent") == key and menu_active(m)
    ]


def app_items(rec: Registry, menus: dict[tuple[str, str], Menu], top: Menu) -> Iterator[Item]:
    """The items of one top-level menu in drawing order, those of a heading together."""
    for menu in shown_under(menus, top):
        if "action" in menu.attrs:
            yield menu_item(rec, menus, menu)
            continue
        section = (f"{menu.module}.{menu.id}", menu.attrs.get("name", ""))
        for child in shown_under(menus, menu):
            yield replace(menu_item(rec, menus, child), section=section)


def menu_groups(rec: Registry) -> tuple[MenuGroup, ...]:
    menus = merged_menus(rec)
    check_menu_references(rec, menus)
    groups = []
    for top in sorted(
        (m for m in menus.values() if menu_ref(m, "parent") is None), key=menu_sequence
    ):
        if "action" in top.attrs:
            raise fail(top.el, "a top-level menuitem is a group and has no action")
        if not menu_active(top):
            continue
        items = tuple(app_items(rec, menus, top))
        groups.append(
            MenuGroup(
                f"{top.module}.{top.id}",
                top.attrs.get("name", ""),
                items,
                menu_sequence(top)[0],
                top.attrs.get("web_icon", ""),
            )
        )
    return tuple(groups)


# Entry points ------------------------------------------------------------------------------------


def build(modules: Sequence[Any]) -> Built:
    registry = Registry(modules)
    arches = inherited(registry)
    by_model: dict[str, dict[str, etree._Element]] = {}
    for (module, rid), arch in arches.items():
        record = registry.records[(module, rid)]
        model = record.text("model")
        if arch.tag not in ROOTS or not model:
            raise fail(arch, f"a view needs a model and a root tag of {', '.join(ROOTS)}")
        if arch.tag in by_model.setdefault(model, {}):
            raise fail(arch, f"model {model} has two {arch.tag} views")
        by_model[model][arch.tag] = arch
    models = {m: model_views(m, views, registry) for m, views in by_model.items()}
    return Built(models, menu_groups(registry))


@lru_cache(maxsize=1)
def load() -> Built:
    for app in apps.get_app_configs():
        name = f"{app.name}.api"  # a model API registers its viewset when its module is imported
        try:
            import_module(name)
        except ModuleNotFoundError as exc:
            if exc.name is None or not name.startswith(exc.name):  # only "no such app or api"
                raise
    return build(settings.SHISO_MODULES)


def clear() -> None:
    _PARSED.clear()
    permission_files.file_root.cache_clear()
    load.cache_clear()
