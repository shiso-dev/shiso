"""The content number of a commit and its submodules (`content_number.py`). It gets signed, so two
different contents must never end up with one number.

Each repository is listed in a process of its own, under its own id and lock: no process ever reads
two copies. The service joins the lists and calculates the number. A commit never changes, so
nothing has to hold the locks together."""

import hashlib
import json
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Protocol

from source.git_service.calls import HEADS, TAGS, _opened, _prepare, holds
from source.git_service.content_number import content_number
from source.git_service.git import Git, git_for
from source.git_service.rules import LARGEST_LIST, Call, Refused, is_commit
from source.git_service.tree import LONGEST_LINK, SUBMODULE

TYPES = {"100644": "file", "100755": "program", "120000": "link"}
NOT_THERE = "commit_gone"

File = tuple[bytes, str, str]  # path, type and the SHA-256 of its content


class Lists(Protocol):
    def call(self, path: str, call: Call, body: bytes) -> bytes: ...


def records(listing: bytes) -> tuple[list[tuple[bytes, str, str]], list[tuple[bytes, str]]]:
    """From `git ls-tree -r -z`: path, type and object of each file, and path and commit of each
    submodule. Refused: what no folder on a disk can be, such as a path twice or below a file."""
    files, submodules = [], []
    seen: set[bytes] = set()
    for line in listing.split(b"\0")[:-1]:
        head, _, path = line.partition(b"\t")
        mode, _, number = head.decode(errors="replace").split(" ", 2)
        names = path.split(b"/")
        if any(one in (b"", b".", b"..") or one.lower() == b".git" for one in names):
            raise Refused("odd_entry")
        if mode == SUBMODULE:
            submodules.append((path, number))
        elif mode in TYPES:
            files.append((path, TYPES[mode], number))
        else:
            raise Refused("odd_entry")
        if path in seen:
            raise Refused("odd_entry")
        seen.add(path)
    _no_path_below(seen)
    return files, submodules


def _no_path_below(paths: set[bytes]) -> None:
    for path in paths:
        while b"/" in path:
            path = path.rpartition(b"/")[0]
            if path in paths:
                raise Refused("odd_entry")


def joined(files: list[File], parts: list[tuple[bytes, list[File]]]) -> list[File]:
    """The files of the main repository with those of each submodule in its folder."""
    found = list(files)
    for folder, inside in parts:
        found += [(folder + b"/" + path, kind, digest) for path, kind, digest in inside]
    paths = {path for path, _, _ in found}
    if len(paths) != len(found):
        raise Refused("odd_entry")
    _no_path_below(paths)
    return found


def _digests(git: Git, where: str, files: list[tuple[bytes, str, str]]) -> dict[str, str]:
    """The SHA-256 of each object, read in parts: a file can be larger than the memory. Each object
    once, however many files have it."""
    numbers = list(dict.fromkeys(number for _, _, number in files))
    links = {number for _, kind, number in files if kind == "link"}
    found = {}
    said = "".join(f"{number}\n" for number in numbers).encode()
    with git.stream(where, "cat-file", "--batch", said=said) as output:
        for number in numbers:
            head = output.readline(100).split()
            if len(head) != 3 or head[:2] != [number.encode(), b"blob"]:
                raise Refused("failed")
            size = int(head[2])
            if number in links and not 0 < size <= LONGEST_LINK:
                raise Refused("odd_entry")
            total = hashlib.sha256()
            while size:
                if not (part := output.read(min(size, 1024 * 1024))):
                    raise Refused("failed")
                if number in links and b"\0" in part:
                    raise Refused("odd_entry")
                total.update(part)
                size -= len(part)
            if output.read(1) != b"\n":
                raise Refused("failed")
            found[number] = total.hexdigest()
    return found


def listing(call: Call, store: Path, authority: str | None) -> dict[str, Any]:
    """The call `/list`, which only the service itself makes: the files of one commit. Paths go as
    Latin-1, so every byte of a name stays what it is."""
    try:
        copy = _opened(call, store)
    except FileNotFoundError:
        raise Refused("no_copy") from None
    # A wrong mark leaves the copy alone: here it can be one that the caller should not have named.
    if not holds(copy / "mark", call.mark):
        raise Refused("no_copy")
    if not holds(copy / "project", str(call.project)):
        raise Refused("other_project")
    _prepare(copy)
    where = f"--git-dir={copy}"
    with git_for(call, time.monotonic() + call.seconds, authority) as git:
        if call.on_branch:
            ask = ("for-each-ref", "--count=1", f"--contains={call.commit}", HEADS, TAGS)
            if not git.run(where, *ask, failures=git.NO_COMMIT):
                raise Refused("loose")
        ask = ("ls-tree", "-r", "-z", "--full-tree", call.commit)
        files, submodules = records(git.run(where, *ask, failures=git.NOT_THERE))
        digests = _digests(git, where, files)
    return {
        "files": [[path.decode("latin-1"), kind, digests[one]] for path, kind, one in files],
        "submodules": [[path.decode("latin-1"), commit] for path, commit in submodules],
    }


class _Commit:
    """One commit while its repositories are listed, within one limit of time and size."""

    def __init__(self, starter: Lists, call: Call) -> None:
        self.starter, self.call = starter, call
        self.deadline = time.monotonic() + call.seconds
        self.listed = 0

    def list(self, repository: int, mark: str, commit: str, on_branch: bool) -> Any:
        left = int(self.deadline - time.monotonic())
        if left < 1:
            raise Refused("time")
        body = {
            "repository": repository, "mark": mark, "project": self.call.project,
            "commit": commit, "on_branch": on_branch, "seconds": left,
        }  # fmt: skip
        inner = replace(self.call, repository=repository, seconds=left)
        answer = self.starter.call("/list", inner, json.dumps(body).encode())
        self.listed += len(answer)
        if self.listed > LARGEST_LIST:
            raise Refused("contents")
        found = json.loads(answer)
        files = [(path.encode("latin-1"), kind, digest) for path, kind, digest in found["files"]]
        return files, {path.encode("latin-1"): one for path, one in found["submodules"]}


def number(starter: Lists, call: Call) -> dict[str, str]:
    """The call `/number`. The caller says which repository lies in which folder; which folders
    there are, and at which commit each, the tree alone says."""
    whole = _Commit(starter, call)
    files, submodules = whole.list(call.repository, call.mark, call.commit, False)
    wanted = {folder.encode(): (one, mark) for folder, one, mark in call.parts}
    if wanted.keys() != submodules.keys() or not all(map(is_commit, submodules.values())):
        raise Refused("submodules")
    parts = []
    for folder, commit in sorted(submodules.items()):
        # A submodule of a submodule is an empty folder, which no number has.
        inside, _ = whole.list(*wanted[folder], commit, True)
        parts.append((folder, inside))
    try:
        return {"number": content_number(joined(files, parts))}
    except ValueError:  # no files at all
        raise Refused("odd_entry") from None
