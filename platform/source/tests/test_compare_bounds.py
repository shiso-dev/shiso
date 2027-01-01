"""One hostile commit must not take the memory, the time or the turn of the others when two commits
are compared."""

import itertools
import json
import threading
import time
import tracemalloc
from dataclasses import replace
from typing import Any

import pytest

from source import git_client
from source.git_service import changes, number
from source.git_service.rules import (
    LARGEST_MESSAGE,
    MOST_CHANGED,
    MOST_SUBMODULES,
    Call,
    Refused,
    Side,
    read_call,
)

MB = 1024 * 1024
DIGEST = "a" * 64


class Lists:
    """Answers `/list` with the given files and links."""

    def __init__(self, files: list[str], links: dict[str, str] | None = None) -> None:
        rows = [[path, "file", DIGEST] for path in files]
        rows += [[path, "link", DIGEST] for path in links or {}]
        self.said = json.dumps(
            {"files": rows, "submodules": [], "size": 1, "used": [0, 0, 0], "links": links or {}}
        ).encode()

    def call(self, path: str, call: Call, body: bytes) -> bytes:
        return self.said


def call(folders: list[str], seconds: float = 60) -> Call:
    old = Side("1" * 40, (), tuple(folders))
    return Call(
        repository=1, seconds=seconds, mark="a" * 32, project=1, commit="2" * 40,
        folders=tuple(folders), old=old,
    )  # fmt: skip


def refused(work: Any) -> str:
    with pytest.raises(Refused) as error:
        work()
    return error.value.reason


def seconds_of(work: Any) -> float:
    began = time.process_time()
    work()
    return time.process_time() - began


def test_many_modules_that_link_to_one_large_folder_cost_no_quadratic_time() -> None:
    files = [f"big/{n}" for n in range(20_000)] + [f"m{n}/x" for n in range(2000)]
    links = {f"m{n}/lib": "../big" for n in range(2000)}
    lists = Lists(files, links)
    taken = seconds_of(
        lambda: refused(lambda: changes.compare(lists, call([f"m{n}" for n in range(2000)])))
    )
    assert taken < 10


def test_links_that_multiply_are_refused() -> None:
    """Each folder links twice to the next one: the ways double each time."""
    links = {f"d{n}/{side}": f"../d{n + 1}" for n in range(60) for side in "ab"}
    lists = Lists([f"d{n}/x" for n in range(61)], links)
    assert refused(lambda: changes.compare(lists, call(["d0"]))) == "contents"


def test_a_clock_stops_the_work_inside_a_module(monkeypatch: pytest.MonkeyPatch) -> None:
    links = {f"m/{n}": "nowhere" for n in range(20_000)}
    lists = Lists(["m/x"], links)
    ticks = itertools.count(0, 0.01)
    monkeypatch.setattr(time, "monotonic", lambda: next(ticks))
    assert refused(lambda: changes.compare(lists, call(["m"]))) == "time"


def test_the_largest_comparison_takes_less_than_130_mb() -> None:
    """No file of the two commits is the same, neither in name nor in content."""
    sides = []
    for side in ("a", "b"):
        rows = [
            [f"m{n % 100}/{side}{n:06}" + "x" * 40, "file", f"{side}{n:063}"]
            for n in range(number.MOST_FILES)
        ]
        said = {"files": rows, "submodules": [], "size": 1, "used": [0, 0, 0], "links": {}}
        sides.append(json.dumps(said).encode())
        del rows, said

    class Both(Lists):
        def call(self, path: str, call: Call, body: bytes) -> bytes:
            return sides.pop(0)

    tracemalloc.start()
    try:
        asked = call(["m1"], seconds=600)  # measured for memory; tracemalloc slows it
        assert len(changes.compare(Both([]), asked)["changed"]["m1"]) == number.MOST_FILES // 50
    finally:
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
    assert peak < 130 * MB


class Two(Lists):
    """The old commit has none of the files of the new one."""

    def __init__(self, count: int) -> None:
        self.answers = [Lists([f"m/{n}" for n in range(count)]), Lists(["m/other"])]

    def call(self, path: str, call: Call, body: bytes) -> bytes:
        return self.answers.pop().call(path, call, body)


def test_more_changed_files_than_the_limit_are_refused_not_cut() -> None:
    lists = Two(MOST_CHANGED + 1)
    assert refused(lambda: changes.compare(lists, call(["m"]))) == "contents"


def test_two_hundred_submodules_are_the_most() -> None:
    many = tuple((f"s{n}", 2, "a" * 32) for n in range(MOST_SUBMODULES + 1))
    body = {
        "repository": 1, "mark": "a" * 32, "project": 1, "commit": "2" * 40, "seconds": 5,
        "parts": many, "folders": ["m"],
        "old": {"commit": "1" * 40, "parts": [], "folders": ["m"]},
    }  # fmt: skip
    said = json.dumps(body).encode()
    assert refused(lambda: read_call(said, "/compare")) == "contents"


def test_one_project_takes_one_turn_and_another_goes_on() -> None:
    turns = changes.Turns()
    held = threading.Event()
    end = threading.Event()

    def slow() -> None:
        with turns.of(1, 5):
            held.set()
            end.wait(10)

    threading.Thread(target=slow).start()
    try:
        assert held.wait(5)
        with pytest.raises(Refused), turns.of(1, 0.1):
            pass
        with turns.of(2, 0.1):
            with pytest.raises(Refused), turns.of(3, 0.1):
                pass
        with turns.of(3, 0.1):
            pass
    finally:
        end.set()


def test_a_submodule_at_the_same_commit_in_both_is_listed_once() -> None:
    asked: list[tuple[int, str, bool]] = []

    class Repositories:
        def call(self, path: str, call: Call, body: bytes) -> bytes:
            said = json.loads(body)
            asked.append((said["repository"], said["commit"], said["on_branch"]))
            files = [[f"m{said['commit']}" if said["repository"] > 1 else "x", "file", DIGEST]]
            gitlinks = []
            if said["repository"] == 1:
                moved = "9" * 40 if said["commit"] == "2" * 40 else "8" * 40
                gitlinks = [["s0", moved], *([f"s{n}", "3" * 40] for n in range(1, 200))]
            return json.dumps(
                {"files": files, "submodules": gitlinks, "size": 1, "used": [0, 0, 0]}
            ).encode()

    parts = tuple((f"s{n}", 2 + n, "a" * 32) for n in range(200))
    old = Side("1" * 40, parts, ("s1",))
    compared = replace(call(["s1"]), parts=parts, old=old)
    assert changes.compare(Repositories(), compared) == {"changed": {}}
    assert len(asked) == 203  # both main ones, the 199 that stayed once, the one that moved twice
    assert all(
        on_branch for repository, commit, on_branch in asked if commit in ("3" * 40, "9" * 40)
    )


def test_the_lists_of_submodules_that_are_kept_stay_within_100_mb() -> None:
    """Near the limit of the lists, nearly all in submodules, and each at another commit in the old
    one, so that what is kept is of no use."""
    count, rows_each = 20, 4000

    class Repositories:
        def call(self, path: str, call: Call, body: bytes) -> bytes:
            said = json.loads(body)
            side, repository = said["commit"][0], said["repository"]
            rows, gitlinks = [["x", "file", DIGEST]], []
            if repository == 1:
                commit = "3" * 40 if side == "2" else "4" * 40
                gitlinks = [[f"s{n}", commit] for n in range(count)]
            else:
                rows = [
                    [f"d{repository}/{side}{n:06}{'x' * 150}/{'x' * 149}", "file", f"{side}{n:063}"]
                    for n in range(rows_each)
                ]
            answer = {"files": rows, "submodules": gitlinks, "size": 1, "used": [0, 0, 0]}
            return json.dumps(answer).encode()

    one = Repositories().call(
        "/list", call([]), json.dumps({"commit": "3", "repository": 2}).encode()
    )
    assert number.LARGEST_LISTS * 0.8 < count * len(one) <= number.LARGEST_LISTS
    parts = tuple((f"s{n}", 2 + n, "a" * 32) for n in range(count))
    compared = replace(call(["s0"]), parts=parts, old=Side("1" * 40, parts, ("s0",)))
    tracemalloc.start()
    try:
        changes.compare(Repositories(), compared)
    except Refused as error:
        assert error.reason == "contents"  # the changed names are over their limit
    finally:
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
    assert peak < 100 * MB


def test_an_answer_too_large_to_take_says_something_about_the_commits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Names that are no UTF-8 grow as they are decoded: `compare` then says "all is new"."""
    answer = b"x" * (LARGEST_MESSAGE + 1)
    monkeypatch.setattr(git_client, "_post", lambda *args: (200, answer))
    side = Side("1" * 40, (), ("m",))
    with pytest.raises(git_client.GitServiceError) as error:
        git_client.compare("http://git:1", 1, "a" * 32, 1, side, side, 5)
    assert error.value.reason == "contents"
