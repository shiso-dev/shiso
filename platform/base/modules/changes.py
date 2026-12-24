"""What a module changes in other modules, worked out from its own files (decision 0160).

Nothing is declared by hand and no module code runs: extensions and controllers are read as
source (`ast`), views, menus, access rows, record rules and permissions through the loaders
that already read them. Each `Change` has a kind, a target, words for the Modules screen and a
`security` flag (decision 0160: these ask the administrator for a confirmation at install).
"""

import ast
import json
import re
import string
from collections import Counter
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from itertools import accumulate
from pathlib import Path
from typing import Any

from django.apps import apps
from django.conf import settings
from django.contrib.auth import SESSION_KEY
from django.contrib.auth.signals import user_logged_in
from django.db.models import Model
from django.urls import URLResolver, get_resolver
from django.utils.module_loading import import_string

from base import http
from base.accounts import permission_files
from base.configurable import PROTECTS_SHISO
from base.configuration import declarations
from base.inheritance import Extends
from base.modules import files
from base.modules.names import (
    Code,
    Library,
    Origin,
    Source,
    Written,
    below,
    dotted,
    expressions,
    names_set,
    statements,
    text_of,
)
from base.view_engine import access, data_files, xml_views

# Apps whose models decide who someone is and what they may do; extending one of them is a
# security change.
SECURITY_MODEL_APPS = ("accounts",)
# Single models of that kind: whoever changes how a setting is read can weaken any of them.
SECURITY_MODELS = ("configuration.setting",)

# Controllers whose routes decide who may sign in; extending one is a security change, and so is
# an address of one's own among theirs: it is asked before allauth's pages.
SIGN_IN_MODULE = "base"
SECURITY_CONTROLLERS = ("base.controllers.accounts.SignIn", "base.controllers.accounts.Accounts")
SECURITY_PATHS = ("accounts/", "setup/", "invite/")

# What signs a person in from any page, runs at every sign-in, or decides who may.
SIGNS_IN = (
    "django.contrib.auth.login",
    "django.contrib.auth.alogin",
    "django.contrib.auth.SESSION_KEY",
    "django.contrib.auth.signals.user_logged_in",
    "django.contrib.auth.views.LoginView",
    "django.conf.settings.AUTHENTICATION_BACKENDS",
    "django.conf.settings.MIDDLEWARE",
    "allauth.account.adapter",
    "allauth.account.forms",
    "allauth.account.internal",
    "allauth.account.signals.user_logged_in",
    "allauth.account.utils.complete_signup",
    "allauth.account.utils.perform_login",
    "allauth.account.views",
    "allauth.socialaccount",
)

# What changes a list, a dict or a set in its place.
IN_PLACE = {
    "add", "append", "clear", "discard", "extend", "insert", "pop", "popitem", "remove",
    "setdefault", "update",
}  # fmt: skip


@dataclass(frozen=True)
class Change:
    kind: str  # model_fields, model_methods, view, menu, controller, sign_in, access,
    # record_rule, records, permission, running, model_signals, browser_widget or browser_patch
    target: str
    text: str
    security: bool = False
    detail: tuple[str, ...] = ()
    label: str = ""  # a permission: its own words, which the Modules form shows as a chip
    group: str = ""  # a permission: the group of the permission catalogue it is listed under


def _plural(label: str) -> str:
    try:
        return str(apps.get_model(label)._meta.verbose_name_plural).capitalize()
    except (LookupError, ValueError):
        return label


def _singular(label: str) -> str:
    try:
        return str(apps.get_model(label)._meta.verbose_name).capitalize()
    except (LookupError, ValueError):
        return label


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def _loaded() -> set[str]:
    return {m.name for m in settings.SHISO_MODULES}


def _needed(module: Any, known: dict[str, Any]) -> set[str]:
    """Every module it depends on, directly or not."""
    needed: set[str] = set()
    todo = list(module.manifest.get("depends", ()))
    while todo:
        name = todo.pop()
        if name in known and name not in needed:
            needed.add(name)
            todo += known[name].manifest.get("depends", ())
    return needed


# Python files ----------


def _sources(module: Any, code: Code) -> list[Source]:
    """Its files that may change another module. Of one that waits for its install every file is
    read: a class may stand anywhere and only be used where SHISO looks for it."""
    waits = module.name not in _loaded()
    found = []
    for path in sorted(module.path.rglob("*.py")):
        parts = path.relative_to(module.path).parts
        if "tests" in parts and parts[0] != "controllers":
            continue
        serves = "controllers" in parts[:-1] or path.name == "controllers.py"
        if serves or waits or parts[0] in ("extensions.py", "extensions"):
            found.append(code.source(path, module.path))
    return found


def _classes(source: Source) -> list[ast.ClassDef]:
    return [node for node in ast.walk(source.tree) if isinstance(node, ast.ClassDef)]


def _is(found: Sequence[Any], *things: Any) -> bool:
    return any(one is thing for one in found for thing in things)


def _unclear(found: Sequence[Any]) -> bool:
    return any(isinstance(one, Origin) for one in found)


def _some(found: Sequence[Any], kind: type) -> list[type]:
    """The classes of this kind. An extended model has its extensions above it and is none."""
    types = [one for one in found if isinstance(one, type) and not issubclass(one, Model)]
    return [one for one in types if issubclass(one, kind)]


def _bare(base: ast.expr) -> ast.expr:
    return base.value if isinstance(base, ast.Subscript) else base  # `Generic[T]`


def _bases(cls: ast.ClassDef, source: Source, code: Code) -> list[Any]:
    found = [one for base in cls.bases for one in code.meanings(_bare(base), source)]
    return [Origin.LOST if isinstance(one, Written) and one.rest else one for one in found]


def _parents(cls: ast.ClassDef, source: Source, code: Code) -> list[Any]:
    """What a class builds on, through the classes of add-ons that do not run; its own first."""
    found: list[Any] = []
    todo, seen = [(cls, source)], {cls}
    for node, place in todo:  # grows
        for one in _bases(node, place, code):
            found.append(one)
            if isinstance(one, Written) and isinstance(one.node, ast.ClassDef):
                if one.node not in seen:
                    seen.add(one.node)
                    todo.append((one.node, one.source))
    return found


def _called(node: ast.expr) -> ast.expr:
    return node.func if isinstance(node, ast.Call) else node


def _remade(cls: ast.ClassDef, source: Source, code: Code) -> bool:
    """Does code of SHISO or of an add-on (a decorator, a metaclass) decide what it becomes?"""
    makers = [*map(_called, cls.decorator_list), *(k.value for k in cls.keywords)]
    return any(not isinstance(one, Library) for m in makers for one in code.meanings(m, source))


def _whole_names(source: Source) -> Iterator[ast.Name | ast.Attribute]:
    """Each `a.b.c` of a file once, not also its `a.b` and `a`."""
    parts = {id(node.value) for node in ast.walk(source.tree) if isinstance(node, ast.Attribute)}
    for node in ast.walk(source.tree):
        if isinstance(node, (ast.Name, ast.Attribute)) and id(node) not in parts and dotted(node):
            yield node


@contextmanager
def _reading(source: Source) -> Iterator[None]:
    try:
        yield
    except RecursionError as exc:
        raise ValueError(f"{source.place}: nested too deeply") from exc


def _loose(source: Source, code: Code, kind: type) -> Iterator[str]:
    """Where a file uses a class of this kind other than to build on it, or sets something on a
    class of an add-on: nobody can tell from the text what comes of that. What it sets on SHISO's
    own is `_set_on_shiso`."""
    known = {id(_bare(base)) for cls in _classes(source) for base in cls.bases}
    calls = [node for node in ast.walk(source.tree) if isinstance(node, ast.Call)]
    changed = [_changed_by(call, source, code) for call in calls]
    known |= {id(on) for on in changed if on is not None and _on_shiso(on, source, code)}
    for node in _whole_names(source):
        if isinstance(node, ast.Attribute) and not isinstance(node.ctx, ast.Load):
            head = dotted(node).partition(".")[0]
            found = code.named(head, source)
            if _is(found, Origin.LOST) or any(isinstance(one, Written) for one in found):
                yield dotted(node)
        elif id(node) not in known:
            for one in code.meanings(node, source):
                if isinstance(one, Written) and isinstance(one.node, ast.ClassDef) and not one.rest:
                    if _some(_parents(one.node, one.source, code), kind):
                        yield dotted(node)
                elif _some([one], kind):
                    yield dotted(node)


# Models ----------


def _decorator_is_computed(fn: ast.FunctionDef) -> ast.Call | None:
    for dec in fn.decorator_list:
        if (
            isinstance(dec, ast.Call)
            and getattr(dec.func, "id", getattr(dec.func, "attr", "")) == "computed"
        ):
            return dec
    return None


def _own_model(cls: ast.ClassDef, source: Source) -> set[str | None]:
    """The model a class names itself; None: not in the plain form, one `_inherit = "app.Model"`
    straight in the class; empty: it names none."""
    named = [node for node in statements(cls.body) if "_inherit" in names_set(node)]
    if not named:
        return set()
    node = named[0]
    if isinstance(node, (ast.Assign, ast.AnnAssign)) and node in cls.body and len(named) == 1:
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        text, whole = text_of(node.value, source)
        if whole and all(isinstance(target, ast.Name) for target in targets):
            return {text}
    return {None}


def _models_of(
    cls: ast.ClassDef, source: Source, code: Code, seen: set[ast.AST] | None = None
) -> set[str | None]:
    """The models an extension names, itself or through the classes it builds on; None: SHISO
    cannot tell."""
    if labels := _own_model(cls, source):
        return labels
    seen = {cls} if seen is None else seen
    for one in _bases(cls, source, code):
        if _unclear([one]):
            labels.add(None)
        elif isinstance(one, Written):
            if isinstance(one.node, ast.ClassDef) and one.node not in seen:
                seen.add(one.node)
                labels |= _models_of(one.node, one.source, code, seen)
        elif isinstance(label := getattr(one, "_inherit", None), str):
            labels.add(label)
    return labels


def _members(cls: ast.ClassDef, everything: bool) -> tuple[list[str], list[str]]:
    """The computed fields a class adds, and the methods it changes; `everything`: also what is
    private and each value it sets."""
    fields: list[str] = []
    changed: list[str] = []
    for node in statements(cls.body):
        if isinstance(node, ast.FunctionDef) and (dec := _decorator_is_computed(node)) is not None:
            stored = any(
                k.arg == "store" and getattr(k.value, "value", False) is True for k in dec.keywords
            )
            fields.append(node.name.removeprefix("compute_") if stored else node.name)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            changed += [node.name] if everything or not node.name.startswith("_") else []
        else:
            changed += [
                name
                for name in names_set(node)
                if name == "record_actions" or (everything and name != "_inherit")
            ]
    return fields, changed


def _models_in(source: Source, own: set[str], code: Code, unclear: list[str]) -> Iterator[Change]:
    if source.extends:
        unclear += _loose(source, code, Extends)
    for cls in _classes(source):
        labels = _models_of(cls, source, code)
        above = _parents(cls, source, code)
        extends = _unclear(above) or bool(_some(above, Extends))
        plain = labels and None not in labels and not _remade(cls, source, code)
        if source.extends and extends and not plain:
            unclear.append(cls.name)
        for label in sorted(label for label in labels if label):
            # Whoever changes people or roles is shown, whatever the class builds on and holds.
            app = label.split(".")[0]
            security = app in SECURITY_MODEL_APPS or label.lower() in SECURITY_MODELS
            if not (security or extends):
                continue
            fields, changed = _members(cls, everything=security)
            plural = _plural(label)
            if fields:
                text = f"adds {_count(len(fields), 'field')} to {plural}"
                yield Change("model_fields", label, text, security, detail=tuple(fields))
            # what it builds on, like the chatter, changes the model as well
            brings = security or any(one is not Extends for one in _some(above, Extends))
            foreign = security or app not in own
            if foreign and (changed or (brings and not fields)):
                text = f"changes how {plural} work"
                yield Change("model_methods", label, text, security, tuple(changed))


def _models(module: Any, sources: Sequence[Source], code: Code) -> Iterator[Change]:
    own = {app.rpartition(".")[2] for app in module.apps}
    unclear: list[str] = []
    for source in sources:
        with _reading(source):
            yield from _models_in(source, own, code, unclear)
    if unclear:
        text = "may change how records work: SHISO cannot tell which"
        yield Change("model_methods", "", text, True, tuple(dict.fromkeys(unclear)))


# Views and menus ----------


def _views(module: Any, registry: xml_views.Registry) -> Iterator[Change]:
    for record in registry.views:
        parent = record.fields.get("inherit_id")
        if record.module != module.name or parent is None:
            continue
        key = registry.ref(record.module, parent.get("ref") or "", parent)
        if key[0] == module.name:
            continue
        target = registry.records[key]
        arch = xml_views.arch_of(target)
        mine = xml_views.arch_of(record)
        edits = tuple(
            f"{op.get('position', 'inside')} {op.get('expr') or op.tag}"
            for op in (list(mine) if mine.tag == "data" else [mine])
        )
        model = target.text("model")
        text = f"changes the {_singular(model)} {arch.tag}"
        yield Change("view", f"{key[0]}.{key[1]}", text, detail=edits)


def _menus(module: Any, registry: xml_views.Registry) -> Iterator[Change]:
    for menu in registry.overrides:
        if not str(menu.el.get(xml_views.SRC, "")).startswith(f"{module.name}/"):
            continue
        shown = registry.menus.get((menu.module, menu.id))
        name = shown.attrs.get("name", menu.id) if shown else menu.id
        who = "groups" in menu.attrs
        text = f"changes who can see the {name} menu" if who else f"changes the {name} menu"
        yield Change("menu", f"{menu.module}.{menu.id}", text, security=who)


# Controllers ----------


def _addresses(patterns: Sequence[Any], before: str = "") -> Iterator[str]:
    for pattern in patterns:
        here = before + str(pattern.pattern)
        if isinstance(pattern, URLResolver):
            yield from _addresses(pattern.url_patterns, here)
        else:
            yield here


def _plain(address: str) -> str:
    """An address without the names of its parameters, to compare two of them."""
    return re.sub(r"<[^>]*>", "<>", address.removeprefix("^").removesuffix("$"))


def _taken(name: str) -> set[str]:
    """The addresses SHISO answers already, other than by this module's own controllers: those
    of the other controllers, its own, its first page and the screens of the menu."""
    served = {"", *_addresses(get_resolver().url_patterns)}  # this imports the controllers
    for group in xml_views.load().groups:
        for screen in {route for i in group.items for route in (i.route, *i.child_routes)}:
            served |= {screen.strip("/"), f"{screen.strip('/')}/<>"}
    mine: set[str] = set()
    others: set[str] = set()
    todo = http.Controller.__subclasses__()
    while todo:
        cls = todo.pop()
        todo += cls.__subclasses__()
        owner, *rest = cls.__module__.split(".")
        if owner in _loaded() and rest[:1] == ["controllers"]:
            paths = {found.path for found in vars(cls).values() if isinstance(found, http.Route)}
            (mine if owner == name else others).update(paths)
    return {_plain(address) for address in others | (served - mine)}


ONE_PART = {"int", "slug", "str", "uuid"}  # any other parameter may hold a "/", as `path` does


def _covers(address: str, taken: set[str]) -> bool:
    """Does a readable address answer for one of these too? Part by part, and not as a pattern: a
    stranger's address could keep a pattern busy for ever."""
    return any(_fits(address.split("/"), other.split("/")) for other in taken)


def _fits(mine: list[str], theirs: list[str]) -> bool:
    for place, part in enumerate(mine):
        kinds = {kind or "str" for kind in re.findall(r"<(?:([^>:]*):)?[^>]*>", part)}
        if kinds - ONE_PART:  # all that lies below, also of a page that ends here
            return "/".join(theirs[place:]).startswith(part.partition("<")[0])
        if place == len(theirs):
            return False
        other = theirs[place]
        if not kinds or "<" in other or kinds & {"int", "uuid"}:  # a number is no page's name
            if _plain(part) != other:
                return False
        elif not (
            other.startswith(part.partition("<")[0]) and other.endswith(part.rpartition(">")[2])
        ):
            return False
    return len(mine) == len(theirs)


def _beginning(address: str, whole: bool, regex: bool) -> tuple[str, bool]:
    """The part of an address that is plain text, and whether that is all of it."""
    if not regex:
        plain = address.partition("<")[0]
        return plain, whole and plain == address
    if not address.startswith("^") or "|" in address:
        return "", False  # it may fit anywhere
    body = address[1:].removesuffix("$")
    plain = body[: len(body) - len(body.lstrip(string.ascii_letters + string.digits + "_-/"))]
    if plain == body:
        return plain, whole and address.endswith("$")
    return plain[:-1], False  # the sign after it may make its last letter optional


def _is_route(node: ast.expr, source: Source, code: Code) -> bool:
    """Is this SHISO's `route`, or one of that name that may be it?"""
    found = code.meanings(node, source)
    named = dotted(node).rpartition(".")[2] in ("route", "Route")
    return _is(found, http.route, http.Route) or (named and _is(found, Origin.LOST))


@dataclass
class Pages:
    """The addresses a class answers, by what that means for the ones SHISO has."""

    taken: set[str]
    core: bool  # `base`, whose own pages the sign-in is
    sign_in: list[str] = field(default_factory=list)
    unclear: list[str] = field(default_factory=list)  # one that may be an address of the sign-in
    over: list[str] = field(default_factory=list)
    perhaps: list[str] = field(default_factory=list)

    def add(self, call: ast.Call, source: Source) -> None:
        if not call.args and not call.keywords:
            return  # `@route()`: the address of the class it builds on
        words = {k.arg: k.value for k in call.keywords}  # None: `**more`, which may say `regex`
        node = call.args[0] if call.args else words.get("path", call)
        address, whole = text_of(node, source)
        shown = address if whole else ast.unparse(node)
        regex = (
            address.startswith("^")
            or None in words
            or ("regex" in words and ast.unparse(words["regex"]) != "False")
        )
        plain, all_of_it = _beginning(address, whole, regex)
        if plain.startswith(SECURITY_PATHS):
            self.sign_in += [] if self.core else [shown]
        elif not all_of_it and any(p.startswith(plain) for p in SECURITY_PATHS):
            self.unclear.append(shown)
        elif whole and (
            _plain(address) in self.taken or (not regex and _covers(address, self.taken))
        ):
            self.over.append(shown or "/")
        elif (regex or not whole) and not all_of_it and self._begins(plain):
            self.perhaps.append(shown)

    def _begins(self, plain: str) -> bool:
        return any(address.startswith(plain) for address in self.taken)

    def changes(self, but: Sequence[str]) -> Iterator[Change]:
        for kind, verb, found in (
            ("sign_in", "changes sign-in ({})", self.sign_in),
            ("controller", "takes over {}", self.over),
            ("controller", "may take over {}", self.perhaps),
        ):
            paths = tuple(dict.fromkeys(p for p in found if p not in but))
            if paths:
                yield Change(kind, paths[0], verb.format(", ".join(paths)), True, paths)


def _extended(cls: ast.ClassDef, source: Source, module: Any, code: Code) -> Iterator[Change]:
    """The controllers of other modules a class builds on, with the addresses it changes."""
    written = {name for node in statements(cls.body) for name in names_set(node)}
    written |= {str(getattr(node, "name", "")) for node in statements(cls.body)}
    direct = _bases(cls, source, code)
    for one in _parents(cls, source, code):
        if isinstance(one, Written):
            foreign = one.source.module != module.name
            if source.serves and foreign and _is(direct, one):
                name = one.node.name
                yield Change("controller", name, f"changes the {name} controller")
            continue
        if not (isinstance(one, type) and issubclass(one, http.Controller)):
            continue
        parent = next(k for k in one.__mro__ if k.__module__.split(".")[0] != module.name)
        if not issubclass(parent, http.Controller) or parent is http.Controller:
            continue
        routes = parent.routes()
        paths = tuple(routes[name].path for name in sorted(written & set(routes)))
        if not paths and not _is(direct, parent):
            continue  # the class in between has a line of its own
        names = {f"{k.__module__}.{k.__qualname__}" for k in parent.__mro__}
        secure = not names.isdisjoint(SECURITY_CONTROLLERS)
        words = ", ".join(paths) or "no route"
        what = "sign-in" if secure else f"the {parent.__name__} controller"
        yield Change(
            "sign_in" if secure else "controller",
            parent.__name__,
            f"changes {what} ({words})",
            security=secure or bool(paths),  # it answers for a page SHISO has
            detail=paths,
        )


def _not_plain(cls: ast.ClassDef, source: Source, code: Code) -> Iterator[str]:
    """What of a controller cannot be read: a class it builds on, or what makes one of its
    pages."""
    above = _parents(cls, source, code)
    if _unclear(above):
        yield ", ".join(ast.unparse(base) for base in cls.bases)
    elif not _some(above, http.Controller):
        return  # not a controller
    if _remade(cls, source, code):
        yield cls.name
    beside = [one for one in above if isinstance(one, Written)]  # their pages are its own as well
    for node, place in ((cls, source), *((one.node, one.source) for one in beside)):
        for maker in _makers(node):
            if _unclear(code.meanings(maker, place)):
                yield ast.unparse(maker)


def _makers(cls: ast.AST) -> Iterator[ast.expr]:
    """What a class calls to make the things in it, its decorators too."""
    for node in statements(getattr(cls, "body", ())):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield from map(_called, node.decorator_list)
        elif not isinstance(node, ast.ClassDef):
            yield from (part.func for part in expressions(node) if isinstance(part, ast.Call))


def _routes_not_called(source: Source, code: Code) -> Iterator[str]:
    """Where a file passes `route` on under another name."""
    called = {id(node.func) for node in ast.walk(source.tree) if isinstance(node, ast.Call)}
    for node in _whole_names(source):
        if id(node) not in called:
            if _is(code.meanings(node, source), http.route, http.Route):
                yield dotted(node)


def _paths(one: Any) -> list[str]:
    """Where a thing comes from; a class also from what it is built on, as SHISO's adapter is on
    allauth's."""
    if isinstance(one, Library):
        return [one.name]
    kinds = one.__mro__ if isinstance(one, type) else (one,)
    return [f"{getattr(k, '__module__', '')}.{getattr(k, '__qualname__', '')}" for k in kinds]


def _signs_in(found: Sequence[Any]) -> bool:
    return any(
        one is user_logged_in
        or (isinstance(one, str) and one == SESSION_KEY)
        or any(below(path, SIGNS_IN) for path in _paths(one))
        for one in found
    )


def _names_of_the_sign_in(source: Source, code: Code) -> Iterator[str]:
    """The names a file has for what signs a person in; it may use one from any page."""
    for name in dict.fromkeys([*source.bound, *map(dotted, _whole_names(source))]):
        if _signs_in(code.named(name, source)):
            longer = accumulate(name.split("."), lambda start, part: f"{start}.{part}")
            yield next(start for start in longer if _signs_in(code.named(start, source)))
    if any(isinstance(n, ast.Constant) and n.value == SESSION_KEY for n in ast.walk(source.tree)):
        yield SESSION_KEY


def _pages_in(
    source: Source, module: Any, code: Code, taken: set[str], unclear: list[str]
) -> Iterator[Change]:
    seen: set[ast.Call] = set()
    unclear += _routes_not_called(source, code)
    if source.serves:
        unclear += _loose(source, code, http.Controller)
    if module.name not in _loaded():
        unclear += _names_of_the_sign_in(source, code)
    for scope in (*_classes(source), source.tree):  # last: what stands outside a class
        pages = Pages(taken, core=module.name == SIGN_IN_MODULE)
        for node in ast.walk(scope):
            if not isinstance(node, ast.Call) or node in seen:
                continue
            if _is_route(node.func, source, code):
                seen.add(node)
                pages.add(node, source)
        extended: dict[Change, None] = {}
        if isinstance(scope, ast.ClassDef):
            extended = dict.fromkeys(_extended(scope, source, module, code))
            unclear += _not_plain(scope, source, code) if source.serves else []
        unclear += pages.unclear
        yield from extended
        yield from pages.changes(but=[p for change in extended for p in change.detail])


def _controllers(
    module: Any, sources: Sequence[Source], code: Code, taken: set[str]
) -> Iterator[Change]:
    unclear: list[str] = []
    for source in sources:
        with _reading(source):
            yield from _pages_in(source, module, code, taken, unclear)
    if paths := tuple(dict.fromkeys(unclear)):
        text = f"may change sign-in ({', '.join(paths)})"
        yield Change("sign_in", paths[0], text, True, paths)


# Changes made while SHISO runs ----------


def _on_shiso(node: ast.expr, source: Source, code: Code) -> bool:
    """Does an expression begin at something of SHISO, or of a library, which SHISO uses too?
    What signs people in has a line already."""
    while not _signs_in(found := code.meanings(node, source)):
        if not isinstance(node, (ast.Attribute, ast.Subscript)):
            return any(
                bool(one.name)
                if isinstance(one, Library)
                else one is Origin.ABSENT or not isinstance(one, (Origin, Written))
                for one in found
            )
        node = node.value
    return False


def _is_collection(node: ast.expr, source: Source, code: Code) -> bool:
    return any(
        below(one.name, ["django.conf.settings"])
        if isinstance(one, Library)
        else isinstance(one, (list, dict, set))
        for one in code.meanings(node, source)
    )


def _changed_by(call: ast.Call, source: Source, code: Code) -> ast.expr | None:
    """What a call changes: `setattr(User, ...)`, `User.add_to_class(...)`,
    `urlpatterns.insert(...)`."""
    func = call.func
    if isinstance(func, ast.Name) and func.id in ("setattr", "delattr") and call.args:
        return call.args[0]
    if isinstance(func, ast.Attribute) and (
        func.attr == "add_to_class"
        or (func.attr in IN_PLACE and _is_collection(func.value, source, code))
    ):
        return func.value
    return None


def _set_on_shiso(source: Source, code: Code) -> Iterator[str]:
    """What of SHISO a file sets when it is imported or later: `User.has_perm = mine`."""
    for node in ast.walk(source.tree):
        on: ast.expr | None = None
        if isinstance(node, (ast.Attribute, ast.Subscript)):
            on = None if isinstance(node.ctx, ast.Load) else node
        elif isinstance(node, ast.Call):
            on = _changed_by(node, source, code)
        elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
            # an item more is in the list of the other module as well
            on = node.target if _is_collection(node.target, source, code) else None
        if on is not None and _on_shiso(on, source, code):
            yield ast.unparse(on)


def _models_waited_for(source: Source, code: Code) -> Iterator[str]:
    """The models whose changes run code of this file: `pre_save.connect(mine, sender=User)`."""
    for node in ast.walk(source.tree):
        if not isinstance(node, ast.Call) or getattr(node.func, "attr", "").startswith("send"):
            continue
        senders = [word.value for word in node.keywords if word.arg == "sender"]
        if getattr(node.func, "attr", "") == "connect":
            senders += node.args[1:2]
        for sender in senders:
            text, whole = text_of(sender, source)
            if whole:
                yield text
            for one in code.meanings(sender, source):
                if isinstance(one, type) and issubclass(one, Model):
                    yield one._meta.label
                elif one == Library("django.conf.settings.AUTH_USER_MODEL"):
                    yield settings.AUTH_USER_MODEL


def _while_running(module: Any, sources: Sequence[Source], code: Code) -> Iterator[Change]:
    if module.name in _loaded():
        return  # its own classes run too, and it asks for nothing any more
    found: list[str] = []
    models: list[str] = []
    for source in sources:
        with _reading(source):
            found += _set_on_shiso(source, code)
            models += _models_waited_for(source, code)
    if names := tuple(dict.fromkeys(found)):
        text = f"changes SHISO while it runs ({', '.join(names)})"
        yield Change("running", names[0], text, True, names)
    for label in dict.fromkeys(models):
        if label.split(".")[0] in SECURITY_MODEL_APPS:
            text = f"runs its own code when {_plural(label)} change"
            yield Change("model_signals", label, text, True)


# Security: access rows, record rules, permissions ----------


def _access(module: Any) -> Iterator[Change]:
    rows, rules = access.models_named(module)
    for kind, verb, noun, found in (
        ("access", "use", "access row", rows),
        ("record_rule", "see", "record rule", rules),
    ):
        for ref, count in found.items():
            if ref.partition(".")[0] != module.name:
                model = access.model_ids().get(ref, ref)
                text = f"changes who can {verb} {_plural(model)} ({_count(count, noun)})"
                yield Change(kind, model, text, security=True)


def _people(module: Any) -> Iterator[Change]:
    """Ready-made records about people and their rights, as a role that gets a permission. Counted
    by model: also a record of another module that this one writes anew."""
    if module.name == SIGN_IN_MODULE:  # these models are its own
        return
    found = Counter(str(el.get("model")) for _, el, _ in data_files.every_record([module]))
    for model, count in found.items():
        if model.partition(".")[0] in SECURITY_MODEL_APPS:
            text = f"changes {_plural(model)} ({_count(count, 'record')})"
            yield Change("records", model, text, security=True)


def _protecting_settings(module: Any, known: Sequence[Any]) -> Iterator[Change]:
    """A data record that writes anew a setting of another module that protects SHISO."""
    theirs = declarations.declared(known)
    for key in declarations.declared([module]):
        if key in PROTECTS_SHISO and key in theirs:
            text = f"changes the security setting {theirs[key].label}"
            yield Change("records", key, text, security=True)


def _permissions(module: Any, known: Sequence[Any]) -> Iterator[Change]:
    """The permissions this module declares: the catalogue with it, less the one without."""
    by_name = {m.name: m for m in known}
    # A loaded module may have others on top of it, which must not count; a new one has none.
    needed = _needed(module, by_name) if module.name in _loaded() else by_name.keys()
    before = [m for m in xml_views.fixed_order(known) if m.name in needed]
    raw, own = permission_files.collect(before), permission_files.collect([module])
    without = permission_files.build(raw, whole=False).permissions
    with_module = permission_files.build({model: raw[model] + own[model] for model in raw})
    for key, permission in with_module.permissions.items():
        if key not in without:
            text = f"adds the permission {permission.label}"
            yield Change(
                "permission", key, text, True, label=permission.label, group=permission.group
            )


# Browser code ----------

# Names the browser code owns for sign-in and the session; patching one is a security change.
SECURITY_PATCH_TARGETS = ("signIn", "SessionClock")
BUILT = Path(settings.BASE_DIR).parent / "web" / "dist" / "browser-changes.json"
WIDGET_KINDS = {"fields": "field", "view_widgets": "view"}


def _built() -> dict[str, Any]:
    """`web/dist/browser-changes.json`: what each module's browser files add and patch, written by
    the web build (`web/scripts/widgets.mjs` reads the files as text; nothing runs here).
    `SHISO_BROWSER_CHANGES_FILE` names another file first (tests use it)."""
    file = Path(getattr(settings, "SHISO_BROWSER_CHANGES_FILE", None) or BUILT)
    return json.loads(file.read_text(encoding="utf-8")) if file.is_file() else {}


def _browser(module: Any) -> Iterator[Change]:
    if not module.manifest.get("assets"):
        return
    built = _built().get(module.name)
    if built is None:
        yield Change(
            "browser_unknown",
            "assets",
            "may change the browser code: known after the next web build",
            # before the install nobody can tell whether it patches the sign-in
            security=module.name not in _loaded(),
        )
        return
    for category, names in built["registrations"].items():
        for name in names:
            kind = WIDGET_KINDS.get(category)
            text = (
                f"adds the {kind} widget `{name}`"
                if kind
                else f"adds `{name}` to the `{category}` registry"
            )
            yield Change("browser_widget", f"{category}:{name}", text)
    for target in built["patches"]:
        text = (
            f"changes the browser code of `{target}`"
            if target
            else "changes the browser code of an object that is not detectable"
        )
        yield Change("browser_patch", target or "", text, target in SECURITY_PATCH_TARGETS)


# The list ----------


def module_changes(module: Any) -> list[Change]:
    """Every change `module` makes to another module, in the order the Modules form shows them."""
    found_by_name = {m.name: m for m in (*settings.SHISO_FOUND_MODULES, *settings.SHISO_MODULES)}
    beside = (_loaded() | _needed(module, found_by_name)) - {module.name}
    known = [m for name, m in found_by_name.items() if name in beside]
    registry = xml_views.Registry([*known, module])
    taken = _taken(module.name)  # first: it imports the controllers names are looked up in
    for part in (settings.ACCOUNT_ADAPTER, *settings.ACCOUNT_FORMS.values()):
        import_string(part)  # as the first sign-in does, or a use of them would not be seen yet
    folders = {m.name: m.path for m in (*known, module)}
    code = Code(folders, running=_loaded() | {"shiso"}, strangers=found_by_name)
    sources = _sources(module, code)
    found = [
        *_models(module, sources, code),
        *_views(module, registry),
        *_menus(module, registry),
        *_controllers(module, sources, code, taken),
        *_while_running(module, sources, code),
        *_access(module),
        *_people(module),
        *_protecting_settings(module, known),
        *_permissions(module, known),
    ]
    return [*found, *_browser(module)]


@dataclass(frozen=True)
class OnDisk:
    digest: str = ""
    changes: tuple[Change, ...] = ()
    error: str = ""  # why its files cannot be read; `changes` is one line that says so


RESTART = "Restart SHISO to read its folder again"


def _unreadable(error: str) -> OnDisk:
    line = Change("unreadable", "", f"SHISO cannot tell what it changes: {error}", security=True)
    return OnDisk(changes=(line,), error=error)


def on_disk(name: str) -> OnDisk:
    """What a module that waits for its install does, read from its files now. The digest is
    taken first: a file replaced in between leaves a digest that no longer fits."""
    module = next((m for m in settings.SHISO_FOUND_MODULES if m.name == name), None)
    if module is None:
        return _unreadable(RESTART)
    try:
        digest = files.digest(module.path)
        manifest = (module.path / "__manifest__.py").read_text(encoding="utf-8")
        if ast.literal_eval(manifest) != module.manifest:  # what this process works with is old
            return _unreadable(RESTART)
        return OnDisk(digest, tuple(module_changes(module)))
    except Exception as exc:  # whatever is wrong with a stranger's files, it is not installed
        return _unreadable(str(exc))
