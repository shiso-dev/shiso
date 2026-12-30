"""What a server refuses when it fetches a version, the Git service refuses first.
A server counts over the main repository and its submodules together."""

import contextlib
import io
import json
from typing import Any

import pytest

from source import compare
from source.git_service import changes, number
from source.git_service.content_number import content_number
from source.git_service.rules import REASONS, Call
from source.git_service.tree import Tree
from source.tests.test_compare_bounds import call, refused
from source.tests.test_number_bounds import ONE, line, whole

BLOCK = 4096


class Server:
    """The main repository and its submodules at `s0`, `s1`, each as `git ls-tree` would list it,
    read as a repository's own process reads it."""

    def __init__(self, main: bytes, *inner: bytes) -> None:
        links = b"".join(line(b"s%d" % at, 0, "160000", "commit") for at in range(len(inner)))
        self.listings = [main + links, *inner]
        self.parts = len(inner)

    def call(self, path: str, call_: Call, body: bytes) -> bytes:
        files, submodules, size, used = number.records(self.listings.pop(0))
        said = {
            "files": [[name.decode(), kind, "a" * 64] for name, kind, _ in files],
            "submodules": [[name.decode(), one] for name, one in submodules],
            "size": size,
            "used": used,
        }
        return json.dumps(said).encode()

    def number(self) -> dict[str, str]:
        return number.number(self, whole(self.parts))


def links(count: int, size: int = 1, name: bytes = b"l%d") -> bytes:
    return b"".join(line(name % at, size, "120000") for at in range(count))


def test_links_are_counted_over_the_whole_commit() -> None:
    assert Server(links(5_000), links(5_000)).number()
    assert refused(Server(links(5_000), links(5_001)).number) == "too_many_links"


def test_the_bytes_of_links_are_counted_over_the_whole_commit() -> None:
    one = links(1_100, 4_000)  # 4.4 MB of paths and targets
    assert Server(one).number()
    assert refused(Server(one, one).number) == "links_too_long"


def test_the_lists_are_counted_over_the_whole_commit(monkeypatch: pytest.MonkeyPatch) -> None:
    # A path of 100 bytes takes 164 bytes of a list, and the main one's submodule "s0" 66.
    one = line(b"a" * 100)
    monkeypatch.setattr(number, "MOST_LISTED", 164 + 66 + 164 - 1)
    assert Server(one).number()
    assert refused(Server(one, line(b"b" * 100)).number) == "too_many_files"


def test_the_room_on_a_disk_is_counted_not_the_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    files = line(b"a/b/one") + line(b"a/b/empty", 0) + line(b"a/c", BLOCK + 1)
    # one block, one for the empty file, two for "c", and the folders "a" and "a/b"
    monkeypatch.setattr(number, "LARGEST_CODE", 6 * BLOCK)
    assert Server(files).number()
    monkeypatch.setattr(number, "LARGEST_CODE", 6 * BLOCK - 1)
    assert refused(Server(files).number) == "contents"
    monkeypatch.setattr(number, "LARGEST_CODE", 2 * BLOCK)  # the submodule's own entry takes one
    assert Server(line(b"a")).number()
    assert refused(Server(line(b"a"), line(b"b")).number) == "contents"


def test_a_path_that_linux_cannot_hold_is_refused() -> None:
    folders = b"/".join([b"d" * 100] * 40)
    number.records(line(folders + b"/" + b"f" * (4095 - len(folders) - 1)))
    too_long = line(folders + b"/" + b"f" * (4096 - len(folders) - 1))
    assert refused(lambda: number.records(too_long)) == "odd_entry"


@pytest.mark.parametrize("size,taken", [(4095, True), (4096, False)])
def test_a_link_target_that_linux_cannot_hold_is_refused(size: int, taken: bool) -> None:
    class Git:
        @contextlib.contextmanager
        def stream(self, *args: str, said: bytes) -> Any:
            yield io.BytesIO(f"{ONE} blob {size}\n".encode() + b"x" * size + b"\n")

    def read() -> Any:
        return number._digests(Git(), "", [(b"l", "link", ONE)], targets=False)  # type: ignore[arg-type]

    if taken:
        assert read()
    else:
        assert refused(read) == "odd_entry"


def test_each_reason_has_words_and_leaves_nothing_out_of_a_comparison() -> None:
    for reason in ("too_many_links", "links_too_long", "too_many_files"):
        assert REASONS[reason]
        assert reason in compare.UNJUDGED


def test_a_submodule_in_a_submodule_adds_no_file_and_no_folder() -> None:
    """A server makes no folder for it, so the number is over the files alone, as here."""
    nested = line(b"x") + line(b"lib/web", 0, "160000", "commit")
    said = Server(line(b"a"), nested).number()
    empty = [(b"a", "file", "a" * 64), (b"s0/x", "file", "a" * 64)]
    assert said == {"number": content_number(empty)}


def test_a_chain_of_links_is_followed_once_for_all_modules(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """100 modules reach one folder with a chain of 30 links: the steps grow with the links and the
    modules, not with the two multiplied."""
    chain = {f"lib/l{at}": f"l{at + 1}" for at in range(30)}
    into = {f"m{at}/lib": "../lib" for at in range(100)}
    files = ["lib/l30", *(f"m{at}/x" for at in range(100))]
    rows = [[name, "file", "a" * 64] for name in files]
    rows += [[name, "link", "b" * 64] for name in chain | into]
    answer = {"files": rows, "submodules": [], "size": 1, "used": [0, 0, 0], "links": chain | into}
    said = json.dumps(answer).encode()

    class Lists:
        def call(self, path: str, call_: Call, body: bytes) -> bytes:
            return said

    steps = []
    resolve = Tree.resolve

    def counted(tree: Tree, path: str, deepest: int = 0) -> tuple[str, str]:
        steps.append(path)
        return resolve(tree, path, deepest)

    monkeypatch.setattr(Tree, "resolve", counted)
    modules = [f"m{at}" for at in range(100)]
    assert changes.compare(Lists(), call(modules)) == {"changed": {}}
    # of each commit, each link and each module folder once
    assert len(steps) <= 2 * (len(chain) + len(into) + len(modules))
