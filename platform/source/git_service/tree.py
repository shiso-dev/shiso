"""The tree of a commit as names in memory: where its links lead, and what of it is an Odoo module.
Nothing here opens a file; the contents of the links come from outside (`contents.py`)."""

import os
import re
import sys
import time
from collections.abc import Container, Iterator
from dataclasses import dataclass

from source.git_service.rules import MANIFESTS, Refused

MOST_LINKS = 40  # that Linux follows on one way
LONGEST_LINK = 4096
LONGEST_RESOLVED = 4096  # characters of a way, as much as Linux opens
MOST_STEPS = 2_000_000  # parts of ways that one commit walks, through all its links
FILES = ("100644", "100755")
LINK, SUBMODULE = "120000", "160000"
LINE = re.compile(rb"([0-7]{6}) ([a-z]+) ([0-9a-f]{40}) +([0-9]+|-|BAD)\t(.+)", re.DOTALL)


class Outside(Exception):
    """A way that leaves the repository, or goes in a circle."""


class Deeper(Outside):
    """A way through more folders than the caller follows."""


@dataclass(frozen=True, slots=True)
class Entry:
    mode: str
    number: str
    size: int


def above(path: str) -> Iterator[str]:
    """`path`, and each folder it lies in; the last one is "", the repository itself."""
    while path:
        yield path
        path = path.rpartition("/")[0]
    yield ""


def in_module(path: str, modules: Container[str]) -> bool:
    return any(one in modules for one in above(path))


class Tree:
    def __init__(self, listing: bytes, deadline: float = float("inf")) -> None:
        """From `git ls-tree -r -z --long`. A name that is no UTF-8 keeps its bytes, as Python does
        it for file names, and so counts as one that cannot be shown."""
        self.deadline, self.steps = deadline, MOST_STEPS
        self.entries: dict[str, Entry] = {}
        for line in listing.split(b"\0")[:-1]:
            found = LINE.fullmatch(line)
            if not found:
                raise Refused("failed")
            mode, _, number, size, name = found.groups()
            length = int(size) if size.isdigit() else 0
            kind = sys.intern(mode.decode())
            self.entries[os.fsdecode(name)] = Entry(kind, number.decode(), length)
        self.nested: set[str] = set()  # modules in modules, once `modules` has looked
        self.links: dict[str, str] = {}  # where each points to, once somebody has read them

    def clock(self) -> None:
        """In every loop whose length the commit chooses."""
        if time.monotonic() > self.deadline:
            raise Refused("time")

    def of_mode(self, mode: str) -> list[str]:
        return [path for path, entry in self.entries.items() if entry.mode == mode]

    def resolve(self, path: str, deepest: int = 0) -> tuple[str, str]:
        """Where a path leads, step by step as Linux follows it: a submodule and the way in it, or
        "" and the way in this repository, where something need not be. In a submodule nobody here
        knows what is a link, so a way that goes up again counts as one that leaves. `deepest`: a
        way through more folders than this ends in `Deeper`, as a too long one always does."""
        self.clock()
        todo, at, links, length = path.split("/")[::-1], list[str](), 0, 0
        while todo:
            part = self._walk(todo)
            if part == "..":
                if not at:
                    raise Outside
                length -= len(at.pop()) + 1
            if part in ("", ".", ".."):
                continue
            at.append(part)
            length += len(part) + 1
            if length > LONGEST_RESOLVED or (deepest and len(at) > deepest):
                raise Deeper  # not followed, so a comparison refuses it rather than miss a change
            here = "/".join(at)
            entry = self.entries.get(here)
            if entry and entry.mode == SUBMODULE:
                if ".." in todo:
                    raise Outside
                return here, "/".join(one for one in todo[::-1] if one not in ("", "."))
            if entry and entry.mode == LINK:
                links += 1
                target = self.links.get(here, "")
                if not target or target.startswith("/") or links > MOST_LINKS:
                    raise Outside
                length -= len(at.pop()) + 1
                todo += target.split("/")[::-1]
        return "", "/".join(at)

    def _walk(self, todo: list[str]) -> str:
        """The next part of a way, as long as the commit has steps left: many links to one long
        way walk it again and again."""
        self.steps -= 1
        if self.steps < 0:
            raise Refused("contents")
        return todo.pop()

    def file(self, path: str) -> Entry | None:
        """The file that somebody gets who opens `path`."""
        try:
            submodule, way = self.resolve(path)
        except Outside:
            return None
        entry = None if submodule else self.entries.get(way)
        return entry if entry and entry.mode in FILES else None

    def modules(self) -> dict[str, str]:
        """By folder the name of its manifest. What lies inside a module, such as the modules that
        its tests bring, is part of it and no module of its own."""
        found: dict[str, str] = {}
        for manifest in reversed(MANIFESTS):  # the first one last, so that it stays
            for path in self.entries:
                folder, _, name = path.rpartition("/")
                if name == manifest and self.file(f"{folder}/__init__.py".lstrip("/")):
                    found[folder] = manifest
        self.nested = {
            folder
            for folder in found
            if any(one in found for one in above(folder) if one != folder)
        }
        return {folder: found[folder] for folder in sorted(found.keys() - self.nested)}
