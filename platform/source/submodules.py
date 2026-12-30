"""Where a submodule is, and when one inside a submodule counts. The server's job follows the same
rule; its cases stand in `tests/nested_submodules.json`."""

import posixpath
import re
from collections.abc import Iterable

from source.addresses import AddressRefused, parse, place
from source.git_service.rules import RELATIVE

Place = tuple[str, str]  # host and path
UNREADABLE, ENTERPRISE = "unreadable", "enterprise"


def is_enterprise(where: Place) -> bool:
    """Odoo's own repository is never part of a project's code; it has a job and a key of its
    own on the server."""
    return "/".join(where).lower() == "github.com/odoo/enterprise"


def place_of(address: str, base: Place) -> Place:
    """An address like `../web.git` begins at `base`, the repository whose .gitmodules names it."""
    if not RELATIVE.fullmatch(address):
        where = place(parse(address))
        if {".", ".."} & set(where[1].split("/")):  # another spelling of another place
            raise AddressRefused(address)
        return where
    # Git's HTTP library reads "a//.." another way than `normpath`: after going up, only down.
    down = re.sub(r"^(?:\.\.?/)+", "", address).removesuffix("/").split("/")
    if "%" in address or {"", ".", ".."} & set(down):
        raise AddressRefused(address)
    path = posixpath.normpath(f"{base[1]}/{address}")
    if path.startswith(("..", "/")) or path == ".":
        raise AddressRefused(address)
    return base[0], path.removesuffix(".git")


def own_places(main: str, main_submodules: Iterable[str]) -> set[Place]:
    """Where the main repository's own submodules are: once for a commit, however many nested ones
    are looked up there."""
    base = place(parse(main))
    own = set()
    for address in main_submodules:
        try:
            own.add(place_of(address, base))
        except AddressRefused:  # a problem of its own
            continue
    return own


def to_add(main: str, own: set[Place], outer: str, inner: str) -> str | None:
    """A submodule of a submodule is no problem when the main repository has the same repository as
    a submodule of its own (`own_places`). Otherwise what has to be added there, or UNREADABLE; for
    Odoo Enterprise always ENTERPRISE. The addresses as the .gitmodules files have them, and the
    main repository's own."""
    base = place(parse(main))
    try:
        where = place_of(inner, place_of(outer, base))
    except AddressRefused:
        return UNREADABLE
    if is_enterprise(where):
        return ENTERPRISE
    return None if where in own else "/".join(where)
