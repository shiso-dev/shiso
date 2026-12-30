"""The call `read`: what a commit in the copy holds. Everything in it is hostile. Names and links
are only compared; manifests and requirements.txt are read by a program of their own
(`manifests.py`). What the files say stays in memory: only numbers of objects go through a file."""

import json
import posixpath
import re
import socket
import struct
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from source.git_service import manifests
from source.git_service.calls import HEADS, TAGS, _claim, _opened, _prepare
from source.git_service.git import ENVIRONMENT, Git, git_for
from source.git_service.processes import end, start
from source.git_service.rules import (
    LARGEST_MESSAGE,
    LONGEST_PATH,
    Call,
    Refused,
    is_folder,
    plain,
    submodule_address,
)
from source.git_service.tree import (
    FILES,
    LINK,
    LONGEST_LINK,
    SUBMODULE,
    Entry,
    Outside,
    Tree,
    above,
    in_module,
)

MOST_LISTED = 32 * 1024 * 1024  # some 300,000 files
MOST_MODULES, MOST_LINES, MOST_PROBLEMS = 5000, 5000, 500
LARGEST_GITMODULES = 1024 * 1024
AT_ONCE = 8000  # objects of one question
POINTER = re.compile(rb"version https://(?:git-lfs|hawser)\.github\.com/spec/")
POINTER_SIZES = range(50, 1024)
NOT_THERE = ((re.compile(r"[Nn]ot a valid object name|not a tree object|bad object"),
              "commit_gone"),)  # fmt: skip
NO_COMMIT = ((re.compile(r"no such commit|malformed object name|bad object|missing"), "loose"),)
KINDS = {"manifest": b"m", "requirements": b"r"}
Problem = dict[str, Any]


class Reader:
    """The program that reads manifests, for one commit. When a file ends it, that file has no
    answer, and the next one starts it again."""

    def __init__(self, folder: Path, deadline: float) -> None:
        self.folder, self.deadline = folder, deadline
        self.process: subprocess.Popen[bytes] | None = None
        self.connection: socket.socket | None = None

    def __enter__(self) -> "Reader":
        return self

    def __exit__(self, *_: object) -> None:
        if self.connection:
            self.connection.close()
        if self.process:
            end(self.process)
            for stream in (self.process.stdout, self.process.stderr):
                assert stream
                stream.close()
        self.process = self.connection = None

    def _start(self) -> socket.socket:
        self.connection, theirs = socket.socketpair()
        program = [sys.executable, "-I", "-S", "-W", "ignore", str(Path(manifests.__file__))]
        with theirs:
            # choom: when memory runs out, the kernel ends this one and not the service.
            self.process = start(
                ["choom", "-n", "1000", "--", *program], self.folder, ENVIRONMENT, theirs.fileno()
            )
        return self.connection

    def read(self, kind: str, data: bytes) -> dict[str, Any] | None:
        """None when it did not live to answer."""
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise Refused("time")
        connection = self.connection or self._start()
        connection.settimeout(min(left, manifests.SECONDS * 2))
        try:
            connection.sendall(struct.pack(">cI", KINDS[kind], len(data)) + data)
            (length,) = struct.unpack(">I", self._exactly(connection, 4))
            found: dict[str, Any] = json.loads(self._exactly(connection, length))
            return found
        except (OSError, EOFError):
            self.__exit__()
            return None

    @staticmethod
    def _exactly(connection: socket.socket, count: int) -> bytes:
        data = bytearray()
        while len(data) < count:
            if not (more := connection.recv(count - len(data))):
                raise EOFError
            data += more
        return bytes(data)


def read(call: Call, store: Path, authority: str | None) -> dict[str, Any]:
    try:
        copy = _opened(call, store)
    except FileNotFoundError:
        raise Refused("no_copy") from None
    _claim(copy, call.mark)
    _prepare(copy)
    deadline = time.monotonic() + call.seconds
    with git_for(call, deadline, authority) as git, Reader(git.folder, deadline) as reader:
        return Commit(call, copy, git, reader).read()


def modules_of(tree: Tree) -> dict[str, str]:
    found = tree.modules()
    if len(found) > MOST_MODULES:
        raise Refused("contents")
    return found


def _is_compiled(path: str) -> bool:
    return path.endswith((".pyc", ".pyo")) or "__pycache__" in path.split("/")


class Commit:
    """One commit while it is read."""

    def __init__(self, call: Call, copy: Path, git: Git, reader: Reader) -> None:
        self.call, self.git, self.reader = call, git, reader
        self.where = f"--git-dir={copy}"
        self.problems: list[Problem] = []

    def _problem(
        self, kind: str, file: str, module: str = "", count: int = 1, line: int = 0
    ) -> None:
        file = plain(file, LONGEST_PATH)
        self.problems.append(
            {"kind": kind, "file": file, "module": module, "count": count, "line": line}
        )

    def read(self) -> dict[str, Any]:
        self._on_branch()
        self._list()
        found = modules_of(self.tree)
        modules = {folder: name for folder, name in found.items() if self._shows(folder)}
        self._read_links()
        links, reached = self._links(modules)
        submodules = self._submodules()
        self._odd_entries()
        self._not_source(modules, reached)
        answer = {
            "modules": self._manifests(modules),
            "links": links,
            "submodules": submodules,
            "requirements": self._requirements(modules, links),
        }
        self.problems.sort(key=lambda one: (one["file"], one["kind"], one["line"]))
        if len(self.problems) > MOST_PROBLEMS:
            raise Refused("contents")
        return answer | {"problems": self.problems}

    def _on_branch(self) -> None:
        """Also a commit that a force push took away stays in the copy, so being there is not
        enough."""
        if self.call.on_branch:
            ask = ("for-each-ref", "--count=1", f"--contains={self.call.commit}", HEADS, TAGS)
            if not self.git.run(self.where, *ask, failures=NO_COMMIT):
                raise Refused("loose")

    def _list(self) -> None:
        ask = ("ls-tree", "-r", "-z", "--long", "--full-tree", self.call.commit)
        self.tree = Tree(self.git.run(self.where, *ask, failures=NOT_THERE, most=MOST_LISTED))

    def _shows(self, folder: str) -> bool:
        if folder == "" or is_folder(folder):
            return True
        self._problem("name", folder)
        return False

    def _blobs(self, entries: list[Entry]) -> Iterator[dict[str, bytes]]:
        """What the objects hold, a part of them at a time: together they can be any size."""
        sizes = {entry.number: entry.size for entry in entries}
        part: list[str] = []
        room = 0
        for number, size in sizes.items():
            if part and (room + size > LARGEST_MESSAGE or len(part) == AT_ONCE):
                yield self._ask(part, room)
                part, room = [], 0
            part.append(number)
            room += size
        if part:
            yield self._ask(part, room)

    def _ask(self, numbers: list[str], room: int) -> dict[str, bytes]:
        ask = "".join(f"{number}\n" for number in numbers).encode()
        most = room + 100 * len(numbers)  # a line with number, kind and size before each
        said = self.git.run(self.where, "cat-file", "--batch", said=ask, most=most)
        found, at = {}, 0
        for number in numbers:
            head, _, _ = said[at : at + 100].partition(b"\n")
            name, kind, size = head.split(b" ")
            if (name.decode(), kind) != (number, b"blob"):
                raise Refused("failed")
            at += len(head) + 1
            found[number] = said[at : at + int(size)]
            at += int(size) + 1
        return found

    def _read_links(self) -> None:
        paths = [p for p in self.tree.of_mode(LINK) if self.tree.entries[p].size <= LONGEST_LINK]
        read: dict[str, bytes] = {}
        for part in self._blobs([self.tree.entries[path] for path in paths]):
            read |= part
        for path in paths:
            target = read[self.tree.entries[path].number]
            self.tree.links[path] = "" if b"\0" in target else target.decode(
                errors="surrogateescape"
            )  # fmt: skip

    def _links(self, modules: dict[str, str]) -> tuple[list[dict[str, Any]], set[str]]:
        """The links that lead to modules or into a submodule, and the folders outside of modules
        that a module links to: their files run as the module's own."""
        ways: dict[str, tuple[str, str]] = {}
        for path in self.tree.of_mode(LINK):
            try:
                ways[path] = self.tree.resolve(path)
            except Outside:
                self._problem("link", path)
        reached = self._reached(ways, {*modules, *self.call.folders})
        holds = {folder for one in modules for folder in above(one)}
        while (
            more := {  # also a folder that holds only such links: a link to it leads on
                folder
                for path, (submodule, way) in ways.items()
                if (submodule or way in holds) and not in_module(path, modules)
                for folder in above(path)
            }
            - holds
        ):
            holds |= more
        deep = {one for nested in self.tree.nested for one in above(nested)} - holds
        for path, (submodule, way) in ways.items():
            if way in deep and not submodule and not in_module(path, modules):
                self._problem("link_nested", path)
        found = [
            {"path": path, "submodule": submodule, "to": way,
             "inside": in_module(path, modules) or in_module(path, reached)}
            for path, (submodule, way) in ways.items()
            if (submodule or way in holds) and is_folder(path)
            and all(one == "" or is_folder(one) for one in (submodule, way))
        ]  # fmt: skip
        return sorted(found, key=lambda one: str(one["path"])), reached

    def _reached(self, ways: dict[str, tuple[str, str]], roots: set[str]) -> set[str]:
        reached = set(self.call.folders)
        while True:
            more = {
                way
                for path, (submodule, way) in ways.items()
                if not submodule
                and way not in roots
                and way not in reached
                and any(one in roots or one in reached for one in above(path))
            }
            if not more:
                return reached
            reached |= more

    def _submodules(self) -> list[dict[str, str]]:
        """Which there are, the tree says; .gitmodules has their addresses."""
        addresses = self._addresses()
        found = []
        for path in self.tree.of_mode(SUBMODULE):
            if not is_folder(path):
                self._problem("submodule_path", path)
                continue
            try:
                (text,) = addresses.get(path, [])
                address = submodule_address(text)
            except (ValueError, Refused):  # none, or two
                self._problem("submodule_address", path)
                continue
            commit = self.tree.entries[path].number
            found.append({"path": path, "address": address, "commit": commit})
        return sorted(found, key=lambda one: one["path"])

    def _addresses(self) -> dict[str, list[str]]:
        """By path. Git reads its own file, and no other one that the file names."""
        entry = self.tree.entries.get(".gitmodules")
        if not entry or entry.mode not in FILES or entry.size > LARGEST_GITMODULES:
            return {}
        ask = ("config", f"--blob={entry.number}", "--no-includes", "--null", "--list")
        try:
            said = self.git.run(self.where, *ask)
        except Refused as error:
            if error.reason != "failed":
                raise
            return {}  # not in Git's form
        parts: dict[str, dict[str, str]] = {}
        for line in said.decode(errors="surrogateescape").split("\0")[:-1]:
            key, _, value = line.partition("\n")
            section, _, name = key.rpartition(".")
            if section.startswith("submodule."):
                parts.setdefault(section, {})[name] = value
        found: dict[str, list[str]] = {}
        for part in parts.values():
            path = part.get("path")
            if path is not None and not is_folder(path):
                self._problem("submodule_path", path)
            elif path is not None:
                found.setdefault(path, []).append(part.get("url", ""))
        return found

    def _odd_entries(self) -> None:
        for path, entry in self.tree.entries.items():
            if entry.mode not in (*FILES, LINK, SUBMODULE):
                self._problem("entry", path)

    def _not_source(self, modules: dict[str, str], reached: set[str]) -> None:
        """In a module, or where one links to: compiled Python, which runs instead of the source
        that people read, and pointers of Git LFS, whose files SHISO does not fetch."""
        compiled: dict[str, list[str]] = {}
        small: dict[str, list[str]] = {}
        for path, entry in self.tree.entries.items():
            home = next((one for one in above(path) if one in modules or one in reached), None)
            if home is None:
                continue
            if _is_compiled(path):
                compiled.setdefault(home, []).append(path)
            elif entry.mode in FILES and entry.size in POINTER_SIZES:
                small.setdefault(home, []).append(path)
        entries = [self.tree.entries[path] for paths in small.values() for path in paths]
        pointers = {
            number
            for part in self._blobs(entries)
            for number, data in part.items()
            if POINTER.match(data)
        }
        pointing = {
            home: [path for path in paths if self.tree.entries[path].number in pointers]
            for home, paths in small.items()
        }
        for kind, found in (("compiled", compiled), ("lfs", pointing)):
            for home, paths in found.items():
                if paths:  # many files are named by the folder they all lie in
                    file = paths[0] if len(paths) == 1 else posixpath.commonpath(paths)
                    self._problem(kind, file, home if home in modules else "", count=len(paths))

    def _manifests(self, modules: dict[str, str]) -> list[dict[str, Any]]:
        files = {
            f"{folder}/{name}".lstrip("/"): self.tree.file(f"{folder}/{name}".lstrip("/"))
            for folder, name in modules.items()
        }
        read = self._read_all("manifest", files)
        found = []
        for (folder, name), (file, entry) in zip(modules.items(), files.items(), strict=True):
            said = read.get(file) or {}
            if not entry or said.get("wrong"):
                # The reader works on a hostile file: its number counts only as a line of it.
                line = said.get("line")
                fits = entry and type(line) is int and 0 < line <= entry.size + 1
                self._problem("manifest", file, folder, line=int(line or 0) if fits else 0)
            elif file not in read:
                self._problem("manifest_large", file, folder)
            elif not said:
                self._problem("manifest_ended", file, folder)
            found.append(
                {
                    "folder": folder,
                    "manifest": name,
                    "version": plain(said.get("version", "")),
                    "licence": plain(said.get("licence", "")),
                    "depends": said.get("depends", []),
                    "python": [plain(one) for one in said.get("python", [])],
                    "system": [plain(one) for one in said.get("system", [])],
                }
            )
        return found

    def _requirements(
        self, modules: dict[str, str], links: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """At the top of the repository, in a module, and beside one or beside a link to one."""
        paths = [link["path"] for link in links if not in_module(link["path"], modules)]
        beside = [*modules, *paths]
        folders = {"", *modules, *(folder.rpartition("/")[0] for folder in beside)}
        places = sorted(f"{folder}/requirements.txt".lstrip("/") for folder in folders)
        files = {place: entry for place in places if (entry := self.tree.file(place))}
        read = self._read_all("requirements", files)
        found: list[dict[str, Any]] = []
        for file in files:
            home = file.rpartition("/")[0]
            module = home if home in modules else ""
            said = read.get(file)
            if file not in read or (said and said.get("wrong")):
                self._problem("requirements_large", file, module)
            elif said is None:
                self._problem("requirements_ended", file, module)
            else:
                found += [
                    {"file": file, "line": line, "name": plain(name), "rule": plain(rule),
                     "condition": plain(condition), "marks": marks}
                    for line, name, rule, condition, marks in said["lines"]
                ]  # fmt: skip
            if len(found) > MOST_LINES:
                raise Refused("contents")
        return found

    def _read_all(
        self, kind: str, files: dict[str, Entry] | dict[str, Entry | None]
    ) -> dict[str, dict[str, Any] | None]:
        """What the reader says to each file; one that is too large is left out."""
        wanted = {
            file: entry
            for file, entry in files.items()
            if entry and entry.size <= min(self.call.largest, 2**32 - 1)
        }
        said: dict[str, dict[str, Any] | None] = {}
        for part in self._blobs(list(wanted.values())):
            for number, data in part.items():
                said[number] = self.reader.read(kind, data)
        return {file: said[entry.number] for file, entry in wanted.items()}
