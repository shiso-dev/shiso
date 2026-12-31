"""One hostile commit must not take the memory or the time that all commits share."""

import json
import time
import tracemalloc
from typing import Any

import pytest

from source.git_service import number
from source.git_service.rules import MOST_SUBMODULES, Call, Refused, read_call

ONE = "1" * 40
MB = 1024 * 1024


def line(path: bytes, size: int = 1, mode: str = "100644", kind: str = "blob") -> bytes:
    return f"{mode} {kind} {ONE} {size:>7}\t".encode() + path + b"\0"


def paths(count: int) -> list[bytes]:
    """Each in folders of its own, as deep and long as is taken."""
    folder = b"/".join([b"d"] * (number.MOST_PARTS - 2))
    return [b"%d/%s/f" % (n, folder) for n in range(count)]


def refused(work: Any) -> str:
    with pytest.raises(Refused) as error:
        work()
    return error.value.reason


def test_more_files_than_the_limit_are_refused() -> None:
    listing = b"".join(line(b"%d" % n) for n in range(number.MOST_FILES + 1))
    assert refused(lambda: number.records(listing)) == "contents"


def test_a_path_that_is_too_deep_or_long_is_refused() -> None:
    for path in (b"/".join([b"a"] * (number.MOST_PARTS + 1)), b"a" * (number.LONGEST_NAME + 1)):
        assert refused(lambda path=path: number.records(line(path))) == "odd_entry"


def test_files_larger_together_than_a_server_takes_are_refused() -> None:
    listing = line(b"a", number.LARGEST_CODE) + line(b"b", 1)
    assert refused(lambda: number.records(listing)) == "contents"


def test_deep_folders_cost_no_quadratic_time() -> None:
    listing = b"".join(map(line, paths(20_000)))
    began = time.process_time()
    number.records(listing)
    assert time.process_time() - began < 3


def test_more_than_two_hundred_submodules_are_refused() -> None:
    listing = b"".join(line(b"s%d" % n, 0, "160000", "commit") for n in range(MOST_SUBMODULES + 1))
    assert refused(lambda: number.records(listing)) == "contents"
    body = {
        "repository": 1, "mark": "a" * 32, "project": 1, "commit": ONE, "seconds": 5,
        "parts": [[f"s{n}", 2, "a" * 32] for n in range(MOST_SUBMODULES + 1)],
    }  # fmt: skip
    assert refused(lambda: read_call(json.dumps(body).encode(), "/number")) == "contents"


class Lists:
    """Answers `/list` with as much as the limits allow."""

    def __init__(self, files: int, submodules: int) -> None:
        self.files, self.submodules, self.asked = files, submodules, 0

    def call(self, path: str, call: Call, body: bytes) -> bytes:
        self.asked += 1
        first = self.asked == 1
        rows = [[f"{self.asked}/{n:06}" + "x" * 40, "file", "a" * 64] for n in range(self.files)]
        gitlinks = [[f"s{n}", ONE] for n in range(self.submodules)] if first else []
        return json.dumps(
            {"files": rows, "submodules": gitlinks, "size": 1, "used": [0, 0, 0]}
        ).encode()


def whole(submodules: int) -> Call:
    parts = tuple((f"s{n}", 2, "a" * 32) for n in range(submodules))
    return Call(repository=1, seconds=60, mark="a" * 32, project=1, commit=ONE, parts=parts)


def test_the_number_of_the_largest_commit_takes_less_than_100_mb() -> None:
    lists = Lists(number.MOST_FILES, 0)
    said = lists.call("/list", whole(0), b"")
    lists.call = lambda *_: said  # type: ignore[method-assign]
    tracemalloc.start()
    try:
        number.number(lists, whole(0))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 100 * MB


def test_the_limit_of_files_counts_for_the_whole_commit() -> None:
    lists = Lists(number.MOST_FILES // 2 + 1, 1)
    assert refused(lambda: number.number(lists, whole(1))) == "contents"


def test_a_clock_stops_the_work_between_repositories(monkeypatch: pytest.MonkeyPatch) -> None:
    lists = Lists(1, 5)
    ticks = iter(range(0, 10_000, 20))
    monkeypatch.setattr(time, "monotonic", lambda: next(ticks))
    assert refused(lambda: number.number(lists, whole(5))) == "time"
    assert lists.asked < 6
