"""Where a submodule is, and when one inside a submodule counts. The server's job follows the same
rule; its cases stand in `tests/nested_submodules.json`."""

import posixpath
from collections.abc import Iterable

from source.addresses import AddressRefused, parse, place
from source.git_service.rules import RELATIVE

Place = tuple[str, str]  # host and path
UNREADABLE = "unreadable"


def place_of(address: str, base: Place) -> Place:
    """An address like `../web.git` begins at `base`, the repository whose .gitmodules names it."""
    if not RELATIVE.fullmatch(address):
        return place(parse(address))
    path = posixpath.normpath(f"{base[1]}/{address}")
    if path.startswith(("..", "/")) or path == ".":
        raise AddressRefused(address)
    return base[0], path.removesuffix(".git")


def to_add(main: str, main_submodules: Iterable[str], outer: str, inner: str) -> str | None:
    """A submodule of a submodule is no problem when the main repository has the same repository as
    a submodule of its own. Otherwise what has to be added there, or UNREADABLE. The addresses as
    the .gitmodules files have them, and the main repository's own."""
    base = place(parse(main))
    own = set()
    for address in main_submodules:
        try:
            own.add(place_of(address, base))
        except AddressRefused:  # a problem of its own
            continue
    try:
        where = place_of(inner, place_of(outer, base))
    except AddressRefused:
        return UNREADABLE
    return None if where in own else "/".join(where)
