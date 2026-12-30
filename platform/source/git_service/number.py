"""The content number of a commit and its submodules (`content_number.py`). It gets signed, so two
different contents must never end up with one number.

Each repository is listed in a process of its own, under its own id and lock: no process ever reads
two copies. The service joins the lists and calculates the number. A commit never changes, so
nothing has to hold the locks together."""

import hashlib
import json
import time
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, Protocol

from source.git_service.calls import HEADS, TAGS, _opened, _prepare, holds
from source.git_service.content_number import content_number
from source.git_service.git import Git, git_for
from source.git_service.rules import (
    LARGEST_LIST,
    MOST_SUBMODULES,
    Call,
    Refused,
    is_commit,
)
from source.git_service.rules import (
    LONGEST_NAME as LONGEST_NAME,
)
from source.git_service.tree import LONGEST_LINK, SUBMODULE

TYPES = {"100644": "file", "100755": "program", "120000": "link"}
# What one commit may ask for, submodules included: so that its lists stay below 100 MB of memory in
# the process they are in, and the service calculates one number at a time.
MOST_FILES = 100_000
MOST_PARTS = 64  # folders of a path
LARGEST_TARGETS = 4 * 1024**2  # bytes of all links' targets that a comparison follows
LARGEST_LISTS = 32 * 1024**2  # bytes of the lists of one commit, submodules included
LARGEST_CODE = 5 * 1024**3  # what a server takes for one version

File = tuple[bytes, str, str]  # path, type and the SHA-256 of its content


class Lists(Protocol):
    def call(self, path: str, call: Call, body: bytes) -> bytes: ...


def records(listing: bytes) -> tuple[list[File], list[tuple[bytes, str]], int]:
    """From `git ls-tree -r -z --long`: path, type and object of each file, path and commit of each
    submodule, and the bytes of all files. Refused: what no folder on a disk can be, such as a path
    twice or below a file, and more than the limits."""
    if listing.count(b"\0") > MOST_FILES + MOST_SUBMODULES:
        raise Refused("contents")
    files: list[File] = []
    submodules: list[tuple[bytes, str]] = []
    total = 0
    for line in listing.split(b"\0")[:-1]:
        head, _, path = line.partition(b"\t")
        mode, _, number, size = head.decode(errors="replace").split()
        _check_path(path)
        if mode == SUBMODULE:
            submodules.append((path, number))
        elif mode in TYPES and size.isdigit():
            files.append((path, TYPES[mode], number))
            total += int(size)
        else:
            raise Refused("odd_entry")
    if len(files) > MOST_FILES or len(submodules) > MOST_SUBMODULES or total > LARGEST_CODE:
        raise Refused("contents")
    _no_path_below([path for path, _, _ in files] + [path for path, _ in submodules])
    return files, submodules, total


def _check_path(path: bytes) -> None:
    names = path.split(b"/")
    if len(path) > LONGEST_NAME or len(names) > MOST_PARTS:
        raise Refused("odd_entry")
    if any(one in (b"", b".", b"..") or one.lower() == b".git" for one in names):
        raise Refused("odd_entry")


def _no_path_below(paths: list[bytes]) -> None:
    """No path twice, and none below another. Sorted with the "/" before every other byte, what
    lies below a path follows it at once."""
    keys = sorted(path.replace(b"/", b"\0") for path in paths)
    for before, after in zip(keys, keys[1:], strict=False):
        if after == before or after.startswith(before + b"\0"):
            raise Refused("odd_entry")


def joined(files: list[File], parts: list[tuple[bytes, list[File]]]) -> list[File]:
    """The files of the main repository with those of each submodule in its folder."""
    found = list(files)
    for folder, inside in parts:
        found += [(folder + b"/" + path, kind, digest) for path, kind, digest in inside]
    _no_path_below([path for path, _, _ in found])
    return found


def _digests(
    git: Git, where: str, files: list[tuple[bytes, str, str]], *, targets: bool
) -> tuple[dict[str, str], dict[str, bytes]]:
    """The SHA-256 of each object, read in parts: a file can be larger than the memory. Each object
    once, however many files have it. `targets`: also where each link's object points to."""
    numbers = list(dict.fromkeys(number for _, _, number in files))
    links = {number for _, kind, number in files if kind == "link"}
    found: dict[str, str] = {}
    pointing: dict[str, bytes] = {}
    kept = 0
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
                if targets and number in links:
                    kept += len(part)
                    if kept > LARGEST_TARGETS:
                        raise Refused("contents")
                    pointing[number] = pointing.get(number, b"") + part
            if output.read(1) != b"\n":
                raise Refused("failed")
            found[number] = total.hexdigest()
    return found, pointing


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
        listed = ("ls-tree", "-r", "-z", "--long", "--full-tree", call.commit)
        said = git.run(where, *listed, failures=git.NOT_THERE, most=LARGEST_LIST)
        files, submodules, size = records(said)
        del said
        digests, targets = _digests(git, where, files, targets=call.targets)
    found: dict[str, Any] = {
        "files": [[path.decode("latin-1"), kind, digests[one]] for path, kind, one in files],
        "submodules": [[path.decode("latin-1"), commit] for path, commit in submodules],
        "size": size,
    }
    if call.targets:
        found["links"] = _links(files, targets)
    return found


def _links(files: list[tuple[bytes, str, str]], targets: dict[str, bytes]) -> dict[str, str]:
    """By path where each link points. Many links can share one long target."""
    links = [(path, targets[one]) for path, kind, one in files if kind == "link"]
    if sum(len(path) + len(target) for path, target in links) > LARGEST_TARGETS:
        raise Refused("contents")
    return {path.decode("latin-1"): target.decode("latin-1") for path, target in links}


class _Commit:
    """One commit while its repositories are listed, within one limit of time and size."""

    def __init__(self, starter: Lists, call: Call, targets: bool = False) -> None:
        self.starter, self.call, self.targets = starter, call, targets
        self.deadline = time.monotonic() + call.seconds
        self.listed = self.size = self.said = 0

    def of(self, repository: int, mark: str, commit: str, on_branch: bool) -> Any:
        left = int(self.deadline - time.monotonic())
        if left < 1:
            raise Refused("time")
        body = {
            "repository": repository, "mark": mark, "project": self.call.project,
            "commit": commit, "on_branch": on_branch, "seconds": left, "targets": self.targets,
        }  # fmt: skip
        inner = replace(self.call, repository=repository, seconds=left)
        answer = self.starter.call("/list", inner, json.dumps(body).encode())
        self.said += len(answer)
        if self.said > LARGEST_LISTS:
            raise Refused("contents")
        found = json.loads(answer)
        del answer
        self.listed += len(found["files"])
        self.size += found["size"]
        if self.listed > MOST_FILES or self.size > LARGEST_CODE:
            raise Refused("contents")
        files = found.pop("files")
        for at, (path, kind, digest) in enumerate(files):  # in place: each row once in memory
            files[at] = (path.encode("latin-1"), kind, digest)
        links = {
            path.encode("latin-1"): target.encode("latin-1")
            for path, target in found.get("links", {}).items()
        }
        submodules = {path.encode("latin-1"): one for path, one in found["submodules"]}
        return files, submodules, links

    def gather(
        self, commit: str, parts: Sequence[tuple[str, int, str]], *, on_branch: bool
    ) -> tuple[list[File], dict[bytes, bytes]]:
        """The files and links of the commit and its submodules, as one folder. The caller says
        which repository lies in which folder; which folders there are, and at which commit each,
        the tree alone says. `on_branch`: each submodule's commit has to be on a branch or tag."""
        files, submodules, links = self.of(self.call.repository, self.call.mark, commit, False)
        wanted = {folder.encode(): (one, mark) for folder, one, mark in parts}
        if wanted.keys() != submodules.keys() or not all(map(is_commit, submodules.values())):
            raise Refused("submodules")
        inner = []
        for folder, one in sorted(submodules.items()):
            # A submodule of a submodule is an empty folder, which no number has.
            inside, _, their = self.of(*wanted[folder], one, on_branch)
            inner.append((folder, inside))
            links |= {folder + b"/" + path: target for path, target in their.items()}
        return joined(files, inner), links


def number(starter: Lists, call: Call) -> dict[str, str]:
    """The call `/number`."""
    files, _ = _Commit(starter, call).gather(call.commit, call.parts, on_branch=True)
    try:
        return {"number": content_number(files)}
    except ValueError:  # no files at all
        raise Refused("odd_entry") from None
