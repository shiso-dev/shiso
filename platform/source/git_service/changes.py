"""Which modules differ between two commits, for `source.compare`.

A module is every file it reaches on a server: the commit with its submodules is put together as it
is placed there, and links are followed, out of the module's folder and into submodules. So a change
behind a link is not missed. Everything is bounded; what cannot be judged is refused, never cut."""

import threading
import time
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from source.git_service.number import MOST_FILES, MOST_PARTS, Lists, _Commit
from source.git_service.rules import (
    LONGEST_NAME,
    MOST_CHANGED,
    MOST_CHANGED_BYTES,
    Call,
    Refused,
)
from source.git_service.tree import LINK, MOST_LINKS, Deeper, Entry, Outside, Tree

# What the modules of one commit reach, counted through every link, and the bytes of those names.
MOST_REACHED = 2 * MOST_FILES
MOST_NAMED_BYTES = 16 * 1024**2
AT_ONCE = 2  # commits or pairs of commits whose files are in memory, each below 130 MB


class Turns:
    """Who may work on whole commits now. One project has one turn, so whatever its commits hold,
    another project goes on."""

    def __init__(self) -> None:
        self.all = threading.BoundedSemaphore(AT_ONCE)
        self.projects: defaultdict[int, threading.Lock] = defaultdict(threading.Lock)

    @contextmanager
    def of(self, project: int, seconds: float) -> Iterator[None]:
        deadline = time.monotonic() + seconds
        mine = self.projects[project]
        if not mine.acquire(timeout=min(seconds, threading.TIMEOUT_MAX)):
            raise Refused("busy")
        try:
            left = max(0.0, deadline - time.monotonic())
            if not self.all.acquire(timeout=min(left, threading.TIMEOUT_MAX)):
                raise Refused("busy")
            try:
                yield
            finally:
                self.all.release()
        finally:
            mine.release()


class _Files:
    """The files of one commit and its submodules, as one folder. Names are kept as Latin-1 text,
    one byte for each byte of Git's: decoded, one unusual character would widen a whole name."""

    def __init__(
        self,
        files: list[Any],
        links: dict[bytes, bytes],
        deadline: float,
        same: dict[str, str],
    ) -> None:
        """`same`: of the call, so that what both commits hold is in memory once."""
        self.tree, self.deadline = Tree(b"", deadline), deadline
        files.reverse()
        while files:  # given up as they are taken: the other commit needs the room
            path, kind, digest = files.pop()
            said, name = f"{kind} {digest}", path.decode("latin-1")
            said, name = same.setdefault(said, said), same.setdefault(name, name)
            mode = LINK if kind == "link" else "100644"
            self.tree.entries[name] = Entry(mode, said, 0)
        for path, target in links.items():
            self.tree.links[path.decode("latin-1")] = target.decode("latin-1")
        self.names = sorted(self.tree.entries)
        self.reached = self.named = 0
        self.ways: dict[str, str | None] = {}  # where each path leads, followed once

    def _count(self, name: str) -> None:
        self.reached += 1
        self.named += len(name)
        if len(name) > LONGEST_NAME:
            raise Refused("contents")
        if self.reached > MOST_REACHED or self.named > MOST_NAMED_BYTES:
            raise Refused("contents")
        if time.monotonic() > self.deadline:
            raise Refused("time")

    def _way(self, path: str) -> str | None:
        """Where a path leads, or None when it leads out or in a circle. A way too deep to follow
        could hold a change, so it is refused."""
        if path not in self.ways:
            try:
                way = self.tree.resolve(path, deepest=MOST_PARTS)[1]
            except Deeper:
                raise Refused("contents") from None
            except Outside:
                way = None
            # A chain of links can make the way of a short one very long, and it stays in memory.
            self.named += len(way or "")
            if self.named > MOST_NAMED_BYTES:
                raise Refused("contents")
            self.ways[path] = way
        return self.ways[path]

    def module(self, folder: str) -> dict[str, str]:
        """What a module holds, by the path from the module. A link to a folder brings its files; a
        way through more links than Linux follows cannot be opened, so it ends there."""
        found: dict[str, str] = {}
        way = self._way(folder.encode().decode("latin-1"))
        todo = [] if way is None else [("", way, frozenset([way]))]
        while todo:
            seen, at, passed = todo.pop()
            start = bisect_left(self.names, f"{at}/" if at else "")
            end = bisect_left(self.names, f"{at}0") if at else len(self.names)  # "0" follows "/"
            for index in range(start, end):
                name = self.names[index]
                below = name[len(at) + 1 :] if at else name
                shown = f"{seen}/{below}" if seen else below
                self._count(shown)
                entry = self.tree.entries[name]
                found[shown] = entry.number
                if entry.mode != LINK or (target := self._way(name)) is None:
                    continue
                if file := self.tree.entries.get(target):
                    found[shown] = f"{entry.number} {file.number}"
                elif target not in passed and len(passed) <= MOST_LINKS:
                    todo.append((shown, target, passed | {target}))
        if not found:
            raise Refused("contents")
        return found


def compare(starter: Lists, call: Call) -> dict[str, Any]:
    """The call `/compare`: of each module folder of the new commit that the old one has under the
    same name, the files that differ."""
    old = call.old
    assert old is not None
    whole = _Commit(starter, call, targets=True)
    deadline = whole.deadline
    same: dict[str, str] = {}
    # The new one first: a list it asked for, with the check of the branch, serves the old one too.
    after = _Files(*whole.gather(call.commit, call.parts, on_branch=True), deadline, same)
    whole.begin()
    before = _Files(*whole.gather(old.commit, old.parts, on_branch=False), deadline, same)
    whole.kept.clear()
    was = {folder.rpartition("/")[2]: folder for folder in old.folders}
    changed: dict[str, list[str]] = {}
    count = size = 0
    for folder in call.folders:
        name = folder.rpartition("/")[2]
        if name not in was:
            continue
        one, two = before.module(was[name]), after.module(folder)
        differ = [path for path in one.keys() | two.keys() if one.get(path) != two.get(path)]
        # Before they are decoded, which can take four times the room.
        count += len(differ)
        size += sum(map(len, differ))
        if count > MOST_CHANGED or size > MOST_CHANGED_BYTES:
            raise Refused("contents")
        if differ:
            changed[name] = sorted(map(_shown, differ))
        del one, two, differ
    return {"changed": changed}


def _shown(path: str) -> str:
    """A name as text, unchanged but for what cannot be shown: spaces stay, so that `tests/` is
    never mistaken for another folder."""
    text = path.encode("latin-1").decode("utf-8", "replace")
    return "".join(c if c.isprintable() else "\ufffd" for c in text)
