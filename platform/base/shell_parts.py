"""The parts of the shell each module brings, declared one way.

`shiso` owns the Attention page, the global search, the pinned pages and the answer to an error; it
names no module. A module lists its parts in a `shell.py` at its root, as `schedules.py` lists its
jobs: `ATTENTION`, `SEARCH`, `PINS` and, for a core module only, `SERVER_ERROR`. They are read once
per start, in dependency order. A wrong declaration stops the start and names the module.
"""

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import lru_cache
from importlib import import_module
from operator import attrgetter
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db.models import QuerySet
from django.http import HttpResponse
from django.urls import URLPattern
from rest_framework.request import Request

from base.accounts.authority import AuthorityContext
from base.accounts.level_sets import LEVELS
from base.accounts.list_permissions import list_view
from base.accounts.models import ADMINISTRATOR, NavigationEntry
from base.view_engine import access

logger = logging.getLogger(__name__)

# How soon a kind of attention needs a person; the first sorts on top.
URGENT, SOON, LATER = 0, 1, 2


@dataclass(frozen=True)
class AttentionKind:
    key: str
    status: str  # its wording in the Status column; the search box matches it too
    urgency: int  # URGENT, SOON or LATER
    tone: str  # the look of that wording: its colour and its icon, as in a model's `status_look`
    icon: str
    # More than one row of the kind becomes one line that opens this list, which names exactly them
    # (and takes `client=<id>`); `list_items` is what the line counts, as in "3 environments".
    list_route: str = ""
    list_items: str = ""
    list_detail: str = ""  # what that line says under its name
    first: bool = False  # before the other filters of its urgency


@dataclass(frozen=True)
class AttentionSource:
    """Rows for the Attention page. `items(request, view)` returns `attention_item`s of its kinds;
    a row may bring a `status`, `tone` and `icon` of its own (a server says its own state).

    Who sees them is declared, never decided inside `items`: `viewset` for the rows of a list (the
    caller must be able to read that list, and `view` is that list for them), `permission` for
    something about the installation itself (`administrator`, or a permission that is only "all" or
    "none"; `view` is None), or both, and then both must pass.

    `covers(request, view)` names rows of other sources, as (kind, id), that its own records
    stand for: one problem has one row, so those are left out. It is asked only of who may see
    the source.

    A row of `mine: True` waits for this person's decision (`mine=true` on the page).

    The number on a client is the number of its rows. `clients(request, view)` gives it without
    building them: the client of each row, once for each pair of row and client. Without it the
    rows are built and counted."""

    items: Callable[[Request, Any], list[dict[str, Any]]]
    kinds: tuple[AttentionKind, ...]
    viewset: Any = None
    permission: str = ""
    clients: Callable[[Request, Any], Iterable[int | None]] | None = None
    covers: Callable[[Request, Any], Iterable[tuple[str, str]]] | None = None


def attention_item(
    kind: str,
    obj: Any,
    label: str,
    raised: Any,
    route: str,
    clients: set[int],
    production: bool = False,
    detail: str = "",
) -> dict[str, Any]:
    """`label` is the record's name; `detail` says what is wrong where the kind does not."""
    return {
        "kind": kind,
        "id": str(obj.pk),
        "label": label,
        "detail": detail,
        "raised_at": raised,
        "route": route,
        "clients": clients,
        "production": production,
        "key": f"{raised.isoformat()}|{kind}|{obj.pk}",
    }


def no_clients(request: Request, view: Any) -> Iterable[int | None]:
    """The `clients` of a source whose rows belong to no client."""
    return ()


def _source_view(request: Request, source: AttentionSource) -> tuple[bool, Any]:
    """Whether the caller may see the source, and its `view` for them. The one check: a source is
    asked for rows or clients only after it."""
    from base.accounts.scoping import authority_of

    if source.permission and not access.who_passes(source.permission, "all", authority_of(request)):
        return False, None
    if source.viewset is None:
        return True, None
    view = list_view(request, source.viewset)
    return view is not None, view


def _declared_rows(request: Request, source: AttentionSource, view: Any) -> list[dict[str, Any]]:
    declared = {kind.key for kind in source.kinds}
    rows = []
    for row in source.items(request, view):
        if row["kind"] in declared:
            rows.append(row)
        else:
            logger.error("Attention: a row of the kind %r, which its source lacks", row["kind"])
    return rows


def covered_rows(request: Request) -> set[tuple[str, str]]:
    """The rows that another row stands for, for this caller."""
    cached: set[tuple[str, str]] | None = getattr(request, "attention_covered", None)
    if cached is None:
        cached = set()
        for source in load().attention:
            if source.covers is not None:
                allowed, view = _source_view(request, source)
                cached.update(source.covers(request, view) if allowed else ())
        request.attention_covered = cached  # type: ignore[attr-defined]
    return cached


def attention_rows(request: Request, source: AttentionSource) -> list[dict[str, Any]]:
    """The rows of one source, or none when the caller may not see it; then it is not asked."""
    allowed, view = _source_view(request, source)
    if not allowed:
        return []
    covered = covered_rows(request)
    return [
        row
        for row in _declared_rows(request, source, view)
        if (row["kind"], row["id"]) not in covered
    ]


def attention_clients(request: Request, source: AttentionSource) -> Iterable[int | None]:
    """The client of each of the rows that `attention_rows` gives this caller."""
    allowed, view = _source_view(request, source)
    if not allowed:
        return ()
    kinds = {kind.key for kind in source.kinds}
    # `clients` names no rows, so it cannot leave the covered ones out; `no_clients` has none to
    if source.clients is no_clients or (
        source.clients is not None and not any(kind in kinds for kind, _ in covered_rows(request))
    ):
        return source.clients(request, view)
    return [client for row in attention_rows(request, source) for client in row["clients"]]


@dataclass(frozen=True)
class SearchKind:
    """One kind of the global search: the rows of a list the caller may read, found by the list's
    own search. A hit opens `/<route>/<id>` unless `address` says otherwise."""

    kind: str
    route: str
    viewset: Any
    sequence: int  # the place among the kinds, as Odoo orders things
    related: tuple[str, ...] = ()  # joined for `context` and `address`
    label: Callable[[Any], str] = attrgetter("name")
    context: Callable[[Any], str] | None = None
    address: Callable[[Any], str] | None = None
    text_id: bool = False  # the id is no number, so it is sent as text
    # in place of `label`, for names that depend on who asks
    labels: Callable[[Request, list[Any]], list[str]] | None = None
    # The rows this caller has a page for, where reading one is not enough to open it.
    openable: Callable[[AuthorityContext, QuerySet[Any]], QuerySet[Any]] | None = None


@dataclass(frozen=True)
class Pin:
    """A kind of page a person can pin: `/<route>/<id>` of a list they may read."""

    kind: str  # at most 10 characters (`NavigationEntry.kind`)
    route: str
    viewset: Any


@dataclass(frozen=True)
class Parts:
    attention: tuple[AttentionSource, ...]
    search: tuple[SearchKind, ...]
    pins: tuple[Pin, ...]
    server_error: Callable[..., HttpResponse] | None  # the answer an agent gets


def _viewset_error(viewset: Any) -> str | None:
    # `list_permissions.may_read` lets everybody through a view without a model API.
    if getattr(viewset, "api", None) is None:
        return "needs the viewset of a model API, whose access rows say who may read it"
    return None


def _pin_error(pin: Pin) -> str | None:
    longest = NavigationEntry._meta.get_field("kind").max_length or 0
    if len(pin.kind) > longest:
        return f"is longer than {longest} characters"
    return _viewset_error(pin.viewset)


def _permission_error(permission: str) -> str | None:
    if permission == ADMINISTRATOR:
        return None
    if error := access.who_error(permission, "all"):
        return error
    if LEVELS[permission] - {"none"} != {"all"}:
        return f"permission {permission!r} can be limited to some clients; an installation has none"
    return None


def _source_error(source: AttentionSource) -> str | None:
    if source.viewset is None and not source.permission:
        return "must declare a viewset or a permission"
    if source.clients is not None and not callable(source.clients):
        return "needs a function as `clients`"
    if source.covers is not None and not callable(source.covers):
        return "needs a function as `covers`"
    if source.permission and (error := _permission_error(source.permission)):
        return error
    return None if source.viewset is None else _viewset_error(source.viewset)


def _core_only(module: Any, core_dir: Path, what: str) -> None:
    """Agent routes and answers are for core modules only (`shiso.controllers` refuses the routes),
    and the live process has no session check."""
    if module.path.parent != core_dir:
        raise ImproperlyConfigured(
            f"Module {module.name} is an add-on and may not bring {what}: core modules only"
        )


def _has_live_urls(module: Any, core_dir: Path) -> bool:
    found: bool = (module.path / "live_urls.py").is_file()
    if found:
        _core_only(module, core_dir, "live_urls.py")
    return found


def live_url_patterns(modules: Iterable[Any], core_dir: Path) -> list[URLPattern]:
    """The routes of the async process: `urlpatterns` of each core module's `live_urls.py`."""
    return [
        pattern
        for module in modules
        if _has_live_urls(module, core_dir)
        for pattern in import_module(f"{module.name}.live_urls").urlpatterns
    ]


class _Collector:
    def __init__(self) -> None:
        self.owners: dict[tuple[str, str], str] = {}
        self.attention: list[AttentionSource] = []
        self.search: list[SearchKind] = []
        self.pins: list[Pin] = []
        self.server_error: Callable[..., HttpResponse] | None = None

    def claim(self, module: Any, what: str, key: str, error: str | None = None) -> None:
        if error:
            raise ImproperlyConfigured(f"Module {module.name}: {what} {key!r} {error}")
        if (what, key) in self.owners:
            raise ImproperlyConfigured(
                f"Modules {self.owners[what, key]} and {module.name} both declare {what} {key!r}"
            )
        self.owners[what, key] = module.name

    def add(self, module: Any, shell: Any) -> None:
        for source in getattr(shell, "ATTENTION", ()):
            # Without a kind, nobody checks who may see the rows; an iterator would hide that.
            if not isinstance(source.kinds, tuple) or not source.kinds:
                raise ImproperlyConfigured(
                    f"Module {module.name}: an ATTENTION source needs a tuple of at least one kind"
                )
            for kind in source.kinds:
                self.claim(module, "attention kind", kind.key, _source_error(source))
            self.attention.append(source)
        for search in getattr(shell, "SEARCH", ()):
            self.claim(module, "search kind", search.kind, _viewset_error(search.viewset))
            self.search.append(search)
        for pin in getattr(shell, "PINS", ()):
            self.claim(module, "pin", pin.kind, _pin_error(pin))
            self.pins.append(pin)
        if hasattr(shell, "SERVER_ERROR"):
            self.claim(module, "the agents' error answer", "SERVER_ERROR")
            self.server_error = shell.SERVER_ERROR


def build(modules: Iterable[Any], core_dir: Path) -> Parts:
    """`modules` in dependency order (`load_modules`); add-ons are those outside `core_dir`."""
    parts = _Collector()
    for module in modules:
        has_shell = (module.path / "shell.py").is_file()
        shell = import_module(f"{module.name}.shell") if has_shell else None
        if hasattr(shell, "SERVER_ERROR"):
            _core_only(module, core_dir, "SERVER_ERROR")
        _has_live_urls(module, core_dir)  # refused in the web process too, which never reads it
        parts.add(module, shell)
    return Parts(
        tuple(parts.attention),
        tuple(sorted(parts.search, key=attrgetter("sequence"))),
        tuple(parts.pins),
        parts.server_error,
    )


@lru_cache(maxsize=1)
def load() -> Parts:
    return build(settings.SHISO_MODULES, settings.BASE_DIR)
