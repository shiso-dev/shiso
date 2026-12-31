"""The call `read`: what a commit in the copy holds. Everything in it is hostile. Names and links
are only compared; manifests and requirements.txt are read by a program of their own
(`manifests.py`). What the files say stays in memory: only numbers of objects go through a file."""

import json
import posixpath
import re
import signal
import socket
import struct
import subprocess
import sys
import time
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from source.git_service import manifests
from source.git_service.calls import HEADS, TAGS, _claim, _opened, _prepare
from source.git_service.git import ENVIRONMENT, Git, git_for
from source.git_service.number import answer_bytes, measure
from source.git_service.processes import end, start
from source.git_service.rules import (
    LARGEST_MESSAGE,
    LONGEST_PATH,
    MOST_SUBMODULES,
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

MOST_LISTED = 16 * 1024 * 1024  # of the list of a commit's files
MOST_MODULES, MOST_LINES, MOST_PROBLEMS = 5000, 5000, 500
# Real repositories have a link for each module at most, so these are far above them and keep the
# worst case of one call below 100 MB beside the list of files.
MOST_SYMLINKS = 10_000
MOST_KEPT = 8 * 1024 * 1024  # bytes in memory of targets, ways and the folders above them
# Bytes of what all manifests and requirements say: some 800 for each of the most modules. As
# Python's objects it takes many times that.
MOST_SAID = 4 * 1024 * 1024
LARGEST_GITMODULES = 1024 * 1024
AT_ONCE = 8000  # objects of one question
POINTER = re.compile(rb"version https://(?:git-lfs|hawser)\.github\.com/spec/")
POINTER_SIZES = range(50, 1024)
BAD_CONFIG = ((re.compile(r"bad config"), "bad_config"),)
KINDS = {"manifest": b"m", "requirements": b"r"}
Problem = dict[str, Any]


class Reader:
    """The program that reads manifests, for one commit. When a file ends it, that file has no
    answer, and the next one starts it again."""

    def __init__(self, folder: Path, deadline: float) -> None:
        self.folder, self.deadline = folder, deadline
        self.process: subprocess.Popen[bytes] | None = None
        self.connection: socket.socket | None = None
        self.answered = 0  # bytes of all answers, which stay in memory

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
            if length > LARGEST_MESSAGE:
                raise EOFError
            self.answered += length
            if self.answered > MOST_SAID:
                raise Refused("contents")
            found: dict[str, Any] = json.loads(self._exactly(connection, length))
            return found
        except TimeoutError:
            self.__exit__()
            # Its own alarm ends a slow file long before: this silence is the machine's.
            late = time.monotonic() >= self.deadline
            raise Refused("time" if late else "failed") from None
        except (OSError, EOFError):
            killed = self._killed()
            self.__exit__()
            if killed:  # by the kernel, short of memory: that says nothing about the file
                raise Refused("failed") from None
            return None

    def _killed(self) -> bool:
        assert self.process
        try:  # its connection closes a moment before it can be asked how it ended
            return self.process.wait(1) == -signal.SIGKILL
        except subprocess.TimeoutExpired:
            return False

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
        return Commit(call, copy, git, reader, deadline).read()


def modules_of(tree: Tree) -> dict[str, str]:
    found = tree.modules()
    if len(found) > MOST_MODULES:
        raise Refused("contents")
    return found


def _not_read_by_people(path: str) -> str:
    """The kind of problem of a file that Python takes instead of source, or ""."""
    if path.endswith((".pyc", ".pyo")) or "__pycache__" in path.split("/"):
        return "compiled"
    return "extension" if path.endswith(".so") else ""


class Commit:
    """One commit while it is read."""

    def __init__(self, call: Call, copy: Path, git: Git, reader: Reader, deadline: float) -> None:
        self.call, self.git, self.reader, self.deadline = call, git, reader, deadline
        self.where = f"--git-dir={copy}"
        self.problems: list[Problem] = []
        self.room = MOST_KEPT

    def _keep(self, text: str) -> str:
        self.room -= sys.getsizeof(text)
        if self.room < 0:
            raise Refused("contents")
        return text

    def _problem(
        self, kind: str, file: str, module: str = "", count: int = 1, line: int = 0
    ) -> None:
        file = plain(file, LONGEST_PATH)
        self.problems.append(
            {"kind": kind, "file": file, "module": module, "count": count, "line": line}
        )
        if len(self.problems) > MOST_PROBLEMS:
            raise Refused("contents")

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
            "used": self.used,
        }
        self.problems.sort(key=lambda one: (one["file"], one["kind"], one["line"]))
        return answer | {"problems": self.problems}

    def _on_branch(self) -> None:
        """Also a commit that a force push took away stays in the copy, so being there is not
        enough."""
        if self.call.on_branch:
            ask = ("for-each-ref", "--count=1", f"--contains={self.call.commit}", HEADS, TAGS)
            if not self.git.run(self.where, *ask, failures=self.git.NO_COMMIT):
                raise Refused("loose")

    def _list(self) -> None:
        ask = ("ls-tree", "-r", "-z", "--long", "--full-tree", self.call.commit)
        listed = self.git.run(self.where, *ask, failures=self.git.NOT_THERE, most=MOST_LISTED)
        self._measure(listed)  # first: what it needs for a moment is gone before the tree is made
        self.tree = Tree(listed, self.deadline)

    def _measure(self, listed: bytes) -> None:
        """What the number of a commit counts, of this repository; `reading.py` adds them up."""
        files, submodules, room, used, odd = measure(listed)
        self.used = [len(files), room, *used, answer_bytes(files, submodules)]
        if paths := [path for why, path in odd if why == "path"]:
            self._problem("deep_path", paths[0].decode(errors="replace"), count=len(paths))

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
        links = self.tree.of_mode(LINK)
        if len(links) > MOST_SYMLINKS:
            return  # not followed; `reading.py` says how many there are (`self.used`)
        shown = {path: self.tree.entries[path] for path in links if self._shows(path)}
        entries = [entry for entry in shown.values() if entry.size <= LONGEST_LINK]
        for path, entry in shown.items():
            # Followed here, but no server takes it; a longer one is not followed and is a "link".
            if entry.size == LONGEST_LINK:
                self._problem("long_link", path)
        if sum(entry.size for entry in entries) > MOST_KEPT:
            return  # as above
        targets = {
            number: self._keep("" if b"\0" in data else data.decode(errors="surrogateescape"))
            for part in self._blobs(entries)
            for number, data in part.items()
        }
        for path, entry in shown.items():
            self.tree.links[path] = targets.get(entry.number, "")

    def _ways(self) -> dict[str, tuple[str, str]]:
        """Where each link leads."""
        ways = {}
        for path in self.tree.links:
            try:
                submodule, way = self.tree.resolve(path)
            except Outside:
                self._problem("link", path)
                continue
            if max(len(submodule), len(way)) > LONGEST_PATH:
                self._problem("name", path)
                continue
            ways[path] = (self._keep(submodule), self._keep(way))
        return ways

    def _links(self, modules: dict[str, str]) -> tuple[list[dict[str, Any]], set[str]]:
        """The links that lead to modules or into a submodule, and the folders outside of modules
        that a module links to: their files run as the module's own."""
        ways = self._ways()
        reached = self._reached(ways, {*modules, *self.call.folders})
        # Also a folder that holds only links into submodules or to such folders: a link to it
        # leads on.
        holding, waiting = list(modules), defaultdict[str, list[str]](list)
        for path, (submodule, way) in ways.items():
            if not in_module(path, modules):
                (holding if submodule else waiting[way]).append(path)
        holds = self._folders(holding, waiting)
        deep = self._folders(list(self.tree.nested), {}) - holds
        for path, (submodule, way) in ways.items():
            if way in deep and not submodule and not in_module(path, modules):
                self._problem("link_nested", path)
        found = [
            {"path": path, "submodule": submodule, "to": way,
             "inside": in_module(path, modules) or in_module(path, reached)}
            for path, (submodule, way) in ways.items()
            if (submodule or way in holds)
            and all(one == "" or is_folder(one) for one in (submodule, way))
        ]  # fmt: skip
        return sorted(found, key=lambda one: str(one["path"])), reached

    def _folders(self, paths: list[str], waiting: dict[str, list[str]]) -> set[str]:
        """The folders above the paths, each looked at once. A folder in `waiting` brings the paths
        that waited for it."""
        found: set[str] = set()
        while paths:
            for folder in above(paths.pop()):
                if folder in found:  # and so is everything above it
                    break
                found.add(self._keep(folder))
                paths += waiting.pop(folder, [])
        return found

    def _reached(self, ways: dict[str, tuple[str, str]], roots: set[str]) -> set[str]:
        """The folders that the links in `roots` lead to, and those in there, and so on."""
        starts = roots | {way for _, way in ways.values()}
        leads = defaultdict(list)  # by a folder, where the links under it lead
        for path, (submodule, way) in ways.items():
            for folder in above(path) if not submodule else ():
                if folder in starts:
                    leads[folder].append(way)
        found, todo = set(roots), list(roots)
        while todo:
            for way in leads.pop(todo.pop(), ()):
                if way not in found:
                    found.add(way)
                    todo.append(way)
        return (found - roots) | set(self.call.folders)

    def _submodules(self) -> list[dict[str, str]]:
        """Which there are, the tree says; .gitmodules has their addresses."""
        paths = self.tree.of_mode(SUBMODULE)
        if len(paths) > MOST_SUBMODULES:
            raise Refused("contents")
        addresses = self._addresses()
        found = []
        for path in paths:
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
            said = self.git.run(self.where, *ask, failures=BAD_CONFIG)
        except Refused as error:
            if error.reason != "bad_config":
                raise
            return {}  # not in Git's form
        parts: dict[str, dict[str, list[str]]] = {}
        for line in said.decode(errors="surrogateescape").split("\0")[:-1]:
            key, _, value = line.partition("\n")
            section, _, name = key.rpartition(".")
            if section.startswith("submodule."):
                parts.setdefault(section, {}).setdefault(name, []).append(value)
        found: dict[str, list[str]] = {}
        for part in parts.values():
            paths = part.get("path", [])
            # More than one address, or one section for two paths, is no clear address.
            urls = part.get("url", [""]) if len(paths) == 1 else ["", ""]
            for path in paths:
                if not is_folder(path):
                    self._problem("submodule_path", path)
                else:
                    found.setdefault(path, []).extend(urls)
        return found

    def _odd_entries(self) -> None:
        for path, entry in self.tree.entries.items():
            if entry.mode not in (*FILES, LINK, SUBMODULE):
                self._problem("entry", path)

    def _not_source(self, modules: dict[str, str], reached: set[str]) -> None:
        """In a module, or where one links to: compiled Python, which runs instead of the source
        that people read, and pointers of Git LFS, whose files SHISO does not fetch."""
        unread: dict[str, dict[str, list[str]]] = {"compiled": {}, "extension": {}}
        small: dict[str, list[str]] = {}
        for path, entry in self.tree.entries.items():
            self.tree.clock()
            home = next((one for one in above(path) if one in modules or one in reached), None)
            if home is None:
                continue
            if kind := _not_read_by_people(path):
                unread[kind].setdefault(home, []).append(path)
            # A pointer in place of an extension stops a deploy, like every other one.
            if kind != "compiled" and entry.mode in FILES and entry.size in POINTER_SIZES:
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
        for kind, found in (*unread.items(), ("lfs", pointing)):
            for home, paths in found.items():
                if paths:  # many files are named by the folder they all lie in
                    # Of the first and last only: `commonpath` splits every path into its parts.
                    common = posixpath.commonprefix([min(paths), max(paths)])
                    file = paths[0] if len(paths) == 1 else common.rpartition("/")[0]
                    self._problem(kind, file, home if home in modules else "", count=len(paths))

    def _manifests(self, modules: dict[str, str]) -> list[dict[str, Any]]:
        files = {
            f"{folder}/{name}".lstrip("/"): self.tree.file(f"{folder}/{name}".lstrip("/"))
            for folder, name in modules.items()
        }
        read = self._read_all("manifest", files)
        found, room = [], MOST_SAID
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
            row = {
                "folder": folder,
                "manifest": name,
                "version": plain(said.get("version", "")),
                "licence": plain(said.get("licence", "")),
                "depends": said.get("depends", []),
                "python": [plain(one) for one in said.get("python", [])],
                "system": [plain(one) for one in said.get("system", [])],
            }
            # Many modules can share one file, so what comes out is counted here as well.
            room -= len(json.dumps(row, ensure_ascii=False).encode())
            if room < 0:
                raise Refused("contents")
            found.append(row)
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
