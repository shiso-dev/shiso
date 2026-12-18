"""What a module changes in other modules, worked out from its own files (decision 0160, C3).

Nothing is declared by hand and no module code runs: extensions and controllers are read as
source (`ast`), views, menus, access rows, record rules and permissions through the loaders
that already read them. Each `Change` has a kind, a target, words for the Modules screen and a
`security` flag (decision 0160, C4: these ask the administrator for a confirmation at install).
"""

import ast
import json
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from typing import Any

from django.apps import apps
from django.conf import settings

from base.accounts import permission_files
from base.http import Controller
from base.view_engine import access, xml_views

# Apps whose models decide who someone is and what they may do; overriding one of their methods
# is a security change.
SECURITY_MODEL_APPS = ("accounts",)

# Controllers whose routes decide who may sign in; extending one is a security change.
SECURITY_CONTROLLERS = ("base.controllers.accounts.SignIn",)


@dataclass(frozen=True)
class Change:
    kind: str  # model_fields, model_methods, view, menu, controller, sign_in, access,
    # record_rule, permission, browser_widget or browser_patch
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


def _owner(label: str) -> str | None:
    """The module whose app holds the model."""
    path = apps.get_app_config(apps.get_model(label)._meta.app_label).name
    return next((m.name for m in settings.SHISO_MODULES if path in m.apps), None)


def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"))


# Models ----------


def _decorator_is_computed(fn: ast.FunctionDef) -> ast.Call | None:
    for dec in fn.decorator_list:
        if (
            isinstance(dec, ast.Call)
            and getattr(dec.func, "id", getattr(dec.func, "attr", "")) == "computed"
        ):
            return dec
    return None


def _models(module: Any) -> Iterator[Change]:
    path = module.path / "extensions.py"
    if not path.is_file():
        return
    for cls in (n for n in _parse(path).body if isinstance(n, ast.ClassDef)):
        if not any(getattr(b, "id", getattr(b, "attr", "")) == "Extends" for b in cls.bases):
            continue
        label = next(
            (
                s.value.value
                for s in cls.body
                if isinstance(s, ast.Assign)
                and isinstance(s.value, ast.Constant)
                and any(getattr(t, "id", "") == "_inherit" for t in s.targets)
            ),
            None,
        )
        if not isinstance(label, str):
            continue
        fields: list[str] = []
        methods: list[str] = []
        for fn in (n for n in cls.body if isinstance(n, ast.FunctionDef)):
            if (dec := _decorator_is_computed(fn)) is not None:
                stored = any(
                    k.arg == "store" and getattr(k.value, "value", False) is True
                    for k in dec.keywords
                )
                fields.append(fn.name.removeprefix("compute_") if stored else fn.name)
            elif not fn.name.startswith("_"):
                methods.append(fn.name)
        plural = _plural(label)
        if fields:
            text = f"adds {_count(len(fields), 'field')} to {plural}"
            yield Change("model_fields", label, text, detail=tuple(fields))
        if methods:
            security = label.split(".")[0] in SECURITY_MODEL_APPS
            yield Change(
                "model_methods", label, f"changes how {plural} work", security, tuple(methods)
            )


# Views and menus ----------


def _views(module: Any, registry: xml_views.Registry) -> Iterator[Change]:
    for record in registry.views:
        field = record.fields.get("inherit_id")
        if record.module != module.name or field is None:
            continue
        key = registry.ref(record.module, field.get("ref") or "", field)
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


def _controller_files(module: Any) -> Iterator[Path]:
    for path in sorted(module.path.rglob("*.py")):
        parts = path.relative_to(module.path).parts
        if "tests" not in parts and ("controllers" in parts[:-1] or path.name == "controllers.py"):
            yield path


def _controllers(module: Any) -> Iterator[Change]:
    for path in _controller_files(module):
        tree = _parse(path)
        imported = {
            (alias.asname or alias.name): (node.module, alias.name)
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module and not node.level
            for alias in node.names
        }
        for cls in (n for n in tree.body if isinstance(n, ast.ClassDef)):
            for base in cls.bases:
                source = imported.get(getattr(base, "id", ""))
                if source is None:
                    continue
                try:
                    parent = getattr(import_module(source[0]), source[1], None)
                except ImportError:
                    continue
                if (
                    not (isinstance(parent, type) and issubclass(parent, Controller))
                    or parent is Controller
                ):
                    continue
                if parent.__module__.split(".")[0] == module.name:
                    continue
                routes = parent.routes()
                written = {n.name for n in cls.body if isinstance(n, ast.FunctionDef)} | {
                    t.id
                    for n in cls.body
                    if isinstance(n, ast.Assign)
                    for t in n.targets
                    if isinstance(t, ast.Name)
                }
                paths = tuple(routes[name].path for name in sorted(written & set(routes)))
                secure = f"{parent.__module__}.{parent.__qualname__}" in SECURITY_CONTROLLERS
                words = ", ".join(paths) or "no route"
                if secure:
                    text = f"changes sign-in ({words})"
                else:
                    text = f"changes the {parent.__name__} controller ({words})"
                yield Change(
                    "sign_in" if secure else "controller",
                    parent.__name__,
                    text,
                    security=secure,
                    detail=paths,
                )


# Security: access rows, record rules, permissions ----------


def _access(module: Any) -> Iterator[Change]:
    found = access.build([module])
    for model, rows in found.rows.items():
        if _owner(model) != module.name:
            text = f"changes who can use {_plural(model)} ({_count(len(rows), 'access row')})"
            yield Change("access", model, text, security=True)
    for model, rules in found.rules.items():
        if _owner(model) != module.name:
            text = f"changes who can see {_plural(model)} ({_count(len(rules), 'record rule')})"
            yield Change("record_rule", model, text, security=True)


def _permissions(module: Any, known: Sequence[Any]) -> Iterator[Change]:
    """The permissions this module declares: the catalogue with it, less the one without."""
    by_name = {m.name: m for m in known}
    needed: set[str] = set()
    todo = list(module.manifest.get("depends", ()))
    while todo:
        name = todo.pop()
        if name in by_name and name not in needed:
            needed.add(name)
            todo += by_name[name].manifest.get("depends", ())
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
    known = [m for m in settings.SHISO_MODULES if m.name != module.name]
    registry = xml_views.Registry([*known, module])
    found = [
        *_models(module),
        *_views(module, registry),
        *_menus(module, registry),
        *_controllers(module),
        *_access(module),
        *_permissions(module, known),
    ]
    return [*found, *_browser(module)]
