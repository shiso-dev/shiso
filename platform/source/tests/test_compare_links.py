"""How `compare` follows links, and what it refuses instead of missing a change. The lists of the
commits are given, so no Git and no process is needed."""

import io
import json
import tracemalloc
from contextlib import contextmanager
from typing import Any

import pytest

from source.git_service import changes, number
from source.git_service.rules import LONGEST_NAME, Refused
from source.tests.test_compare_bounds import MB, call, refused


class Commits:
    """The old commit and the new one, each as `path: content`, with its links."""

    def __init__(self, *sides: tuple[dict[str, str], dict[str, str]]) -> None:
        self.sides = list(sides)[::-1]  # the new one is asked for first

    def call(self, path: str, call_: Any, body: bytes) -> bytes:
        files, links = self.sides.pop(0)
        rows = [[name, "file", f"{said:0>64}"] for name, said in files.items()]
        rows += [[name, "link", f"{to!r:0>64.64}"] for name, to in links.items()]
        return json.dumps(
            {"files": rows, "submodules": [], "size": 1, "used": [0, 0, 0], "links": links}
        ).encode()


def found(old: Any, new: Any, *folders: str) -> dict[str, list[str]]:
    said: dict[str, list[str]] = changes.compare(Commits(old, new), call(list(folders)))["changed"]
    return said


def test_a_change_behind_links_and_in_a_circle_is_seen() -> None:
    links = {"b": "c", "m/a": "../b", "c/back": "../m", "m/self": "."}
    old = ({"m/x": "1", "c/y": "1"}, links)
    new = ({"m/x": "1", "c/y": "2"}, links)
    assert found(old, new, "m") == {"m": ["a/y"]}


def test_only_the_target_of_a_link_changes() -> None:
    files = {"m/x": "1", "one/y": "1", "two/y": "1"}
    assert found((files, {"m/l": "../one"}), (files, {"m/l": "../two"}), "m") == {"m": ["l"]}


def test_a_way_too_deep_to_follow_is_refused_not_left_out() -> None:
    deep = "d/" * (number.MOST_PARTS + 1) + "x"
    side = ({"m/x": "1"}, {"m/l": deep})
    assert refused(lambda: found(side, side, "m")) == "contents"


def test_a_name_through_links_that_is_too_long_is_refused() -> None:
    names = ["n" * 200 + str(at) for at in range(25)]
    files = {f"d{at}/x": "1" for at in range(25)}
    links = {f"d{at}/{name}": f"../d{at + 1}" for at, name in enumerate(names[:-1])}
    assert LONGEST_NAME < sum(map(len, names[:-1]))
    side = (files, links)
    assert refused(lambda: found(side, side, "d0")) == "contents"


def test_the_lists_of_one_commit_together_are_limited(monkeypatch: pytest.MonkeyPatch) -> None:
    class Many(Commits):
        def call(self, path: str, call_: Any, body: bytes) -> bytes:
            first = json.loads(body)["repository"] == 1
            links = {f"l{at}": "x" * 4000 for at in range(1000)}
            rows = [[name, "link", "a" * 64] for name in links]
            gitlinks = [[f"s{at}", "1" * 40] for at in range(100)] if first else []
            said = {
                "files": rows,
                "submodules": gitlinks,
                "size": 1,
                "used": [0, 0, 0],
                "links": links,
            }
            return json.dumps(said).encode()

    asked = call([])
    parts = tuple((f"s{at}", 2, "a" * 32) for at in range(100))
    whole = number._Commit(Many(), asked, targets=True)
    tracemalloc.start()
    try:
        assert refused(lambda: whole.gather("1" * 40, parts, on_branch=True)) == "too_many_files"
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 150 * MB


class Git:
    """`cat-file --batch` of links, each object with its own target."""

    def __init__(self, targets: dict[str, bytes]) -> None:
        self.said = b"".join(
            f"{one} blob {len(data)}\n".encode() + data + b"\n" for one, data in targets.items()
        )

    @contextmanager
    def stream(self, *args: str, said: bytes) -> Any:
        yield io.BytesIO(self.said)


def links(count: int) -> tuple[Git, list[tuple[bytes, str, str]]]:
    targets = {f"{at:040}": b"x" * 4000 for at in range(count)}
    return Git(targets), [(b"%d" % at, "link", one) for at, one in enumerate(targets)]


def test_targets_of_links_are_kept_only_when_asked_and_only_to_a_limit() -> None:
    git, files = links(2000)
    digests, targets = number._digests(git, "", files, targets=False)  # type: ignore[arg-type]
    assert len(digests) == 2000 and targets == {}
    git, files = links(2000)
    with pytest.raises(Refused):
        number._digests(git, "", files, targets=True)  # type: ignore[arg-type]


def test_names_and_folders_that_are_not_ascii_come_back_as_they_are() -> None:
    old: Any = ({"caf\u00e9/\U0001f600.py": "1"}, {})
    new: Any = ({"caf\u00e9/\U0001f600.py": "2"}, {})

    class Utf8(Commits):
        def call(self, path: str, call_: Any, body: bytes) -> bytes:
            files, _ = self.sides.pop(0)
            rows = [[n.encode().decode("latin-1"), "file", f"{v:0>64}"] for n, v in files.items()]
            return json.dumps(
                {"files": rows, "submodules": [], "size": 1, "used": [0, 0, 0], "links": {}}
            ).encode()

    said = changes.compare(Utf8(old, new), call(["caf\u00e9"]))
    assert said == {"changed": {"caf\u00e9": ["\U0001f600.py"]}}


def test_long_names_with_an_unusual_character_take_less_than_100_mb() -> None:
    """Near the limit of the lists of one commit, and no file of the two the same."""
    sides = []
    for side in ("a", "b"):
        deep = "/".join(["\U0001f600" + "x" * 195] * 19)
        rows = [
            [f"m/{deep}/{side}{n}".encode().decode("latin-1"), "file", f"{side}{n:063}"]
            for n in range(3900)
        ]
        said = {"files": rows, "submodules": [], "size": 1, "used": [0, 0, 0], "links": {}}
        sides.append(json.dumps(said, ensure_ascii=False).encode())
        del rows, said
    assert number.LARGEST_LISTS * 0.4 < len(sides[0]) <= number.LARGEST_LISTS

    class Both:
        def call(self, path: str, call_: Any, body: bytes) -> bytes:
            return sides.pop(0)

    tracemalloc.start()
    try:
        assert len(changes.compare(Both(), call(["m"]))["changed"]["m"]) == 7800
    except Refused as error:
        assert error.reason == "contents"  # the changed names are over their limit
    finally:
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
    assert peak < 100 * MB


@pytest.mark.parametrize("below", ["", "/n{n}"], ids=["one_way", "each_its_own"])
def test_ways_that_links_make_long_are_not_held_in_memory(below: str) -> None:
    """Each link of a chain adds a long name, so a short link leads to a way of 150 KB."""
    links = {f"x{at}": f"x{at + 1}/" + "y" * 4000 for at in range(38)}
    links |= {f"m/l{n}": "../x0" + below.format(n=n) for n in range(600)}
    side = ({"m/x": "1"}, links)
    tracemalloc.start()
    try:
        assert refused(lambda: found(side, side, "m")) == "contents"
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 100 * MB
