"""What the names in a module's Python files stand for, worked out without running them.

A name leads to everything its file may give it: the object itself when it comes from a module
that runs already, the class or function as it is written when it comes from one that does not.
Where that cannot be told, it says so, and `changes` shows the administrator a line instead of
leaving it out (decision 0160).
"""

import ast
import builtins
import sys
from collections.abc import Iterable, Iterator, Sequence
from contextlib import suppress
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from django.apps import apps
from django.conf import settings


class Origin(Enum):
    MADE = "made"  # a value its file works out
    LOST = "lost"  # nobody can say
    ABSENT = "absent"  # of a module that runs, but this process has not loaded it


@dataclass(frozen=True)
class Library:
    """Python's own, or of a library: nothing of SHISO."""

    name: str  # its dotted path; empty: something a library made


# What only wraps a page: a decorator made by one of these is of the library too. Any other call
# may hand out whatever it is asked for (`import_string`, `partial`, `getattr`).
DECORATORS = (
    "django.contrib.auth.decorators",
    "django.views.decorators",
    "rest_framework.decorators",
)
CACHES = ("functools.lru_cache",)  # these too, unless they are given the function itself


@dataclass(frozen=True, eq=False)
class Source:
    path: Path
    place: str  # its path inside the module
    module: str
    tree: ast.Module
    bound: dict[str, list[Any]]  # a dotted path, a class or function, or `Origin.MADE`
    stars: list[str]  # what the file takes every name of
    values: dict[str, list[ast.expr]]  # what a name is set to, where that is all it ever is
    texts: dict[str, str]  # the names that stand for one text wherever the file sets them
    serves: bool = False  # it stands where SHISO looks for controllers
    extends: bool = False  # ... and for extensions of models


@dataclass(frozen=True, eq=False)
class Written:
    """A class or function of a module that does not run."""

    node: ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
    source: Source
    rest: str = ""  # what was asked of it and is not written there, as `as_view`


def statements(body: Iterable[ast.AST]) -> Iterator[ast.AST]:
    """The statements of a class or file, those under a condition too."""
    for node in body:
        yield node
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield from statements(c for c in ast.iter_child_nodes(node) if _holds(c))


def _holds(node: ast.AST) -> bool:
    return isinstance(node, (ast.stmt, ast.ExceptHandler, ast.match_case))


def expressions(statement: ast.AST) -> Iterator[ast.AST]:
    """What a statement is made of, without the statements in it."""
    for child in ast.iter_child_nodes(statement):
        if not _holds(child):
            yield child
            yield from expressions(child)


def names_set(statement: ast.AST) -> list[str]:
    """The names a statement gives a value (`a: int` gives none)."""
    if isinstance(statement, ast.AnnAssign) and statement.value is None:
        return []
    if isinstance(statement, (ast.Import, ast.ImportFrom)):
        return [alias.asname or alias.name.partition(".")[0] for alias in statement.names]
    return [n.id for n in expressions(statement) if isinstance(n, ast.Name) and _stored(n)]


def _stored(node: ast.Name | ast.Attribute) -> bool:
    return not isinstance(node.ctx, ast.Load)


def dotted(node: ast.expr) -> str:
    """`a.b.c` as a text; empty for any other expression."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    return ".".join([node.id, *reversed(parts)]) if isinstance(node, ast.Name) else ""


def _imports(node: ast.Import | ast.ImportFrom, here: Sequence[str]) -> Iterator[tuple[str, str]]:
    """Each name an import binds, with the dotted path it stands for."""
    if isinstance(node, ast.Import):
        for alias in node.names:
            top = alias.name.partition(".")[0]
            yield alias.asname or top, alias.name if alias.asname else top
        return
    package = [*here[: -node.level]] if node.level else []
    for alias in node.names:
        parts = [*package, *filter(None, [node.module]), alias.name]
        yield alias.asname or alias.name, ".".join(parts)


def _bound(tree: ast.Module, here: Sequence[str]) -> dict[str, list[Any]]:
    bound: dict[str, list[Any]] = {}
    for node in ast.walk(tree):
        found: list[tuple[str | None, Any]] = []
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            found = [*_imports(node, here)]
        elif isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            found = [(node.name, node)]
        elif isinstance(node, ast.Name) and _stored(node):
            found = [(node.id, Origin.MADE)]
        elif isinstance(node, ast.arg):
            found = [(node.arg, Origin.MADE)]
        elif isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)):
            found = [(node.name, Origin.MADE)]
        elif isinstance(node, ast.MatchMapping):
            found = [(node.rest, Origin.MADE)]
        for name, value in found:
            if name:
                bound.setdefault(name, []).append(value)
    return bound


def _values(tree: ast.Module, bound: dict[str, list[Any]]) -> dict[str, list[ast.expr]]:
    values: dict[str, list[ast.expr]] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                if isinstance(target, ast.Name):
                    values.setdefault(target.id, []).append(node.value)
    # each time the name is set counts, or it may be something else by then
    return {name: found for name, found in values.items() if len(found) == len(bound[name])}


def _texts(values: dict[str, list[ast.expr]]) -> dict[str, str]:
    texts: dict[str, str] = {}
    for name, found in values.items():
        said = {node.value if isinstance(node, ast.Constant) else None for node in found}
        if len(said) == 1 and isinstance(text := said.pop(), str):
            texts[name] = text
    return texts


def text_of(node: ast.expr | None, source: Source) -> tuple[str, bool]:
    """The text an expression begins with, and whether that is all of it."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value, True
    if isinstance(node, ast.Name) and node.id in source.texts:
        return source.texts[node.id], True
    parts: list[ast.expr] = []
    if isinstance(node, ast.JoinedStr):
        parts = [
            p.value
            if isinstance(p, ast.FormattedValue) and p.conversion == -1 and p.format_spec is None
            else p
            for p in node.values
        ]
    elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        parts = [node.left, node.right]
    text = ""
    for part in parts:
        more, whole = text_of(part, source)
        text += more
        if not whole:
            return text, False
    return text, bool(parts)


def read(path: Path, root: Path) -> Source:
    """One file of the module whose folder is `root`."""
    rel = path.relative_to(root)
    try:
        tree = ast.parse(path.read_bytes())  # bytes: Python reads the coding line itself
    except (SyntaxError, ValueError, MemoryError, RecursionError) as exc:
        line = f", line {number}" if (number := getattr(exc, "lineno", None)) else ""
        reason = getattr(exc, "msg", exc)
        raise ValueError(f"{rel.as_posix()}{line}: {reason}") from exc
    here = (root.name, *rel.with_suffix("").parts)
    bound = _bound(tree, here)
    stars = [taken.removesuffix(".*") for taken in bound.pop("*", [])]
    values = {} if stars else _values(tree, bound)
    return Source(
        path=path,
        place=rel.as_posix(),
        module=root.name,
        tree=tree,
        bound=bound,
        stars=stars,
        values=values,
        texts=_texts(values),
        serves="controllers" in rel.parts[:-1] or path.name == "controllers.py",
        extends=rel.as_posix() in ("extensions.py", "extensions/__init__.py"),
    )


def _within(node: Any, rest: str, source: Source) -> list[Any]:
    """What `rest` leads to inside a class or function."""
    head, _, more = rest.partition(".")
    found: list[Any] = []
    for inner in statements(node.body) if head and isinstance(node, ast.ClassDef) else ():
        if getattr(inner, "name", "") == head:
            found += _within(inner, more, source)
        elif head in names_set(inner):
            found.append(Origin.MADE)
    return found or [Written(node, source, rest)]


def _running(name: str) -> list[Any]:
    """The object a dotted path leads to in the modules that run; empty: there is none."""
    parts = name.split(".")
    for cut in range(len(parts), 0, -1):
        if (found := sys.modules.get(".".join(parts[:cut]))) is None:
            continue
        for part in parts[cut:]:
            if not hasattr(found, part):
                return []
            found = getattr(found, part)
        return [found]
    return []


def below(name: str, places: Iterable[str]) -> bool:
    """Is a dotted path one of these, or something in one of them?"""
    return any(name == place or name.startswith(f"{place}.") for place in places)


class Code:
    """The Python of the modules a file may import from. `folders`: where those lie that do not
    run, by name; `running`: the names of those that do; `strangers`: found, but not to be
    imported from here."""

    def __init__(
        self, folders: dict[str, Path], running: Iterable[str], strangers: Iterable[str]
    ) -> None:
        self.folders, self.running, self.strangers = folders, {*running}, {*strangers}
        self._files: dict[Path, Source] = {}
        self._named: dict[tuple[Path, str], list[Any]] = {}
        self._open: set[tuple[Path, str]] = set()  # the names it is looking up now

    def source(self, path: Path, root: Path) -> Source:
        if path not in self._files:
            self._files[path] = read(path, root)
        return self._files[path]

    def meanings(self, node: ast.expr, source: Source) -> list[Any]:
        """Everything an expression may stand for: objects that run, `Written` ones, those of a
        `Library`, origins."""
        if isinstance(node, ast.Call):
            return self._given(node, source)
        name = dotted(node)
        if not name:
            return [Origin.LOST]
        found = self.named(name, source)
        if not found and hasattr(builtins, name.partition(".")[0]):
            return [Library(name)]
        return found or [Origin.LOST]

    def named(self, name: str, source: Source) -> list[Any]:
        """Everything a file may mean by a dotted name; empty: it has no such name."""
        key, head = (source.path, name), (source.path, name.partition(".")[0])
        if key in self._named:
            return self._named[key]
        if head in self._open:  # the way leads back to where it began
            return [Origin.LOST]
        self._open.add(head)
        try:
            self._named[key] = self._look_up(name, source)
        finally:
            self._open.remove(head)
        return self._named[key]

    def _look_up(self, name: str, source: Source) -> list[Any]:
        head, dot, rest = name.partition(".")
        found: list[Any] = []
        for value in dict.fromkeys(source.bound.get(head, ())):
            if isinstance(value, str):
                found += self._follow(f"{value}.{rest}" if dot else value) or [self._none(value)]
            elif value is not Origin.MADE:
                found += _within(value, rest, source)
            elif rest or head not in source.values:
                found.append(value)
            else:
                found += (one for node in source.values[head] for one in self._given(node, source))
        for star in source.stars:
            # `import *` of a library that runs gives only the names it has
            if star not in sys.modules or hasattr(sys.modules[star], head):
                found += self._follow(f"{star}.{name}")
        return found

    def _none(self, path: str) -> Origin:
        return Origin.ABSENT if path.partition(".")[0] in self.running else Origin.LOST

    def _given(self, node: ast.expr, source: Source) -> list[Any]:
        """What a call hands out, where that is certain."""
        found = self.meanings(node.func, source) if isinstance(node, ast.Call) else []
        if isinstance(node, ast.Call) and len(found) == 1 and isinstance(found[0], Library):
            name = found[0].name
            constant = all(isinstance(given, ast.Constant) for given in node.args)
            if below(name, DECORATORS) or (constant and below(name, CACHES)):
                return [Library("")]
            label = ".".join(text_of(given, source)[0] for given in node.args)
            if name == "django.contrib.auth.get_user_model":
                label = settings.AUTH_USER_MODEL
            if name in ("django.contrib.auth.get_user_model", "django.apps.apps.get_model"):
                with suppress(LookupError, ValueError):
                    return [apps.get_model(label)]
        return [Origin.MADE]

    def _follow(self, name: str) -> list[Any]:
        """What a dotted path leads to; empty: there is no such name."""
        top, *parts = name.split(".")
        if top in self.running:
            return _running(name)
        if top not in self.folders:
            return [Origin.LOST if top in self.strangers else Library(name)]
        root = self.folders[top]
        for cut in range(len(parts), -1, -1):
            place = root.joinpath(*parts[:cut])
            files = (place / "__init__.py", *([place.with_suffix(".py")] if cut else []))
            if file := next((f for f in files if f.is_file()), None):
                rest = ".".join(parts[cut:])
                return self.named(rest, self.source(file, root)) if rest else [Origin.MADE]
        return [Origin.LOST]
