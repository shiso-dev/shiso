"""Collects every module's controllers into URL patterns.

Each module may have a `controllers` package. A controller that another module subclasses is
replaced by the subclass; a subclass of a subclass wins over it. Several modules may extend one
controller: the loader combines them into one class, the later module first, so `super()` chains
through all (decision 0160). "Later" is dependency order, then module name. Unrelated modules
that override the same route are chained and logged as a warning naming both. Two modules that
declare one new path must depend on each other, or startup stops with a message naming both.
The agent protocol (`agent/`) is core only: an add-on's route never answers such an address.
"""

import importlib
import itertools
import logging
import pkgutil
import sys
from pathlib import Path

from django.urls import ResolverMatch, URLPattern, path, re_path

from base.accounts.session_timeout import view_exempt
from base.http import Controller
from shiso.modules import Module, ModuleError

logger = logging.getLogger("shiso.modules")


def _import_controllers(module: Module) -> list[type[Controller]]:
    if not (module.path / "controllers" / "__init__.py").is_file():
        return []
    package = importlib.import_module(f"{module.name}.controllers")
    for info in pkgutil.walk_packages(package.__path__, f"{package.__name__}."):
        importlib.import_module(info.name)
    found: list[type[Controller]] = []
    for name in sorted(n for n in sys.modules if n.startswith(f"{package.__name__}.")):
        for cls in vars(sys.modules[name]).values():
            if (
                isinstance(cls, type)
                and issubclass(cls, Controller)
                and cls.__module__ == name
                and cls not in found
            ):
                found.append(cls)
    return found


def _load_order(modules: list[Module]) -> dict[str, int]:
    """Dependency order, ties broken by module name (not by where the folder was found)."""
    order: dict[str, int] = {}
    while len(order) < len(modules):
        done = set(order)
        ready = [
            m.name for m in modules if m.name not in done and set(m.manifest["depends"]) <= done
        ]
        order[min(ready)] = len(order)
    return order


def _dependencies(modules: list[Module]) -> dict[str, set[str]]:
    """Each module with everything it depends on, directly or not."""
    needs: dict[str, set[str]] = {}
    for m in modules:  # dependencies come first, so theirs are known
        needs[m.name] = {d for dep in m.manifest["depends"] for d in (dep, *needs[dep])}
    return needs


def _related(needs: dict[str, set[str]], a: str, b: str) -> bool:
    return a in needs[b] or b in needs[a]


def _owner(cls: type) -> str:
    return cls.__module__.split(".")[0]


def _warn_overlaps(
    cls: type[Controller],
    kids: list[type[Controller]],
    effs: list[type[Controller]],
    needs: dict[str, set[str]],
) -> None:
    """Unrelated modules that override the same route are chained; say so."""
    inherited = cls.routes()
    own = [{a for a, r in e.routes().items() if inherited.get(a) is not r} for e in effs]
    for i, j in itertools.combinations(range(len(effs)), 2):
        same = own[i] & own[j]
        if same and not _related(needs, _owner(kids[i]), _owner(kids[j])):
            paths = sorted(effs[i].routes()[a].path for a in same)
            logger.warning(
                "Modules %s and %s both override route %s of controller %s; "
                "chained through super(), %s first",
                _owner(kids[i]),
                _owner(kids[j]),
                ", ".join(map(repr, paths)),
                cls.__name__,
                _owner(kids[j]),
            )


def _effective(
    cls: type[Controller],
    children: dict[type, list[type[Controller]]],
    order: dict[str, int],
    needs: dict[str, set[str]],
) -> type[Controller]:
    """The class served for `cls`: every subclass's effective class, combined; the later module
    comes first, so its override of a shared route runs first."""
    kids = sorted(children.get(cls, []), key=lambda k: order[_owner(k)])
    effs = [_effective(k, children, order, needs) for k in kids]
    _warn_overlaps(cls, kids, effs, needs)
    if len(effs) < 2:
        return effs[0] if effs else cls
    return type(cls.__name__, tuple(reversed(effs)), {})  # later module first: super() chains


def _served(
    defined: list[type[Controller]], order: dict[str, int], needs: dict[str, set[str]]
) -> list[type[Controller]]:
    """The controllers that get URLs: each root class, as its subclasses replace it."""
    children: dict[type, list[type[Controller]]] = {}
    for cls in defined:
        parent = next((b for b in cls.__bases__ if b in defined), None)
        if parent is not None:
            children.setdefault(parent, []).append(cls)
    roots = [c for c in defined if not any(b in defined for b in c.__bases__)]
    return list(dict.fromkeys(_effective(c, children, order, needs) for c in roots))


class AddOnPattern(URLPattern):
    """An add-on's route. It is asked by address, not judged by its text: a pattern can be spelled
    in too many ways to see from it which addresses it fits."""

    def resolve(self, path: str) -> ResolverMatch | None:
        return None if path.startswith("agent/") else super().resolve(path)


def _patterns(
    served: list[type[Controller]],
    core: set[str],
    order: dict[str, int],
    needs: dict[str, set[str]],
) -> list[URLPattern]:
    entries: dict[str, tuple[str, URLPattern]] = {}  # route path -> (declaring module, pattern)
    for cls in served:
        instance = cls()
        for route in cls.routes().values():
            module = _owner(route.owner or cls)
            if module not in core and route.path.lstrip("^").startswith("agent/"):
                raise ModuleError(
                    f"Module {module} is an add-on and may not declare agent route {route.path!r}"
                )
            make = re_path if route.regex else path
            view = route.view_for(instance)
            if module not in core and view_exempt(view):
                raise ModuleError(
                    f"Module {module} is an add-on and may not declare route {route.path!r}: "
                    "its view skips the session checks (decision 0186)"
                )
            pattern = make(route.path, view, route.kwargs, name=route.name)
            if module not in core:
                pattern = AddOnPattern(
                    pattern.pattern, pattern.callback, pattern.default_args, pattern.name
                )
            if route.path in entries:
                other = entries[route.path][0]
                if not _related(needs, other, module):
                    raise ModuleError(
                        f"Modules {other} and {module} both declare the route {route.path!r}; "
                        "one must depend on the other"
                    )
                if order[module] < order[other]:
                    continue  # the dependent module's route stays
            entries[route.path] = (module, pattern)
    return [pattern for _, pattern in entries.values()]


def build_patterns(modules: list[Module], core_dir: Path) -> list[URLPattern]:
    """`modules` in dependency order (`load_modules`); add-ons are those outside `core_dir`."""
    order = _load_order(modules)
    needs = _dependencies(modules)
    core = {m.name for m in modules if m.path.parent == core_dir}
    defined = [cls for m in modules for cls in _import_controllers(m)]
    return _patterns(_served(defined, order, needs), core, order, needs)
