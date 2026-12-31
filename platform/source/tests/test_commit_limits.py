"""Everything a commit can make large, many or slow has an end, in the Git service: memory and
processor time are measured in a process of their own, on a commit planted in a copy."""

import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

import source
from source.git_service import contents, manifests, tree
from source.git_service.rules import Refused

PLATFORM = str(Path(source.__file__).resolve().parents[1])
MB = 1024 * 1024
MODULE = [("100644", "m/__init__.py", b""), ("100644", "m/__manifest__.py", b"{}")]

# Reads one commit as the call does, and says what came out, the processor time and the peak of the
# memory of this process alone.
CHILD = """
import json, re, sys, time
from pathlib import Path
from source.git_service import contents, processes
from source.git_service.rules import Call, Refused
# Looks at every process of this machine after each program; the service's container has few.
processes._strays = lambda: []
call = Call(repository=1, seconds=120, mark="a" * 32, commit=sys.argv[1], largest=1048576)
before = time.process_time()
try:
    found = contents.read(call, Path(sys.argv[2]), None)
    out = {"reason": "", "kinds": sorted({one["kind"] for one in found["problems"]}),
           "modules": len(found["modules"]), "submodules": len(found["submodules"]),
           "addresses": [one["address"] for one in found["submodules"]],
           "followed": len(found["links"]), "links": found["used"][3],
           "link_bytes": found["used"][4]}
except Refused as error:
    out = {"reason": error.reason}
peak = int(re.search(r"VmHWM:\\s+(\\d+)", Path("/proc/self/status").read_text())[1]) // 1024
print(json.dumps(out | {"peak": peak, "cpu": time.process_time() - before}))
"""

File = tuple[str, str, bytes]  # mode, path, content (of a submodule: the number of its commit)


def _stream(files: list[File]) -> bytes:
    out = [b"commit refs/heads/main\ncommitter T <t@example.com> 1 +0000\ndata 1\nx\n"]
    for mode, path, data in files:
        if mode == "160000":
            out.append(b"M 160000 %s %s\n" % (data, path.encode()))
        else:
            out.append(b"M %s inline %s\n" % (mode.encode(), path.encode()))
            out.append(b"data %d\n%s\n" % (len(data), data))
    return b"".join(out)


@pytest.fixture
def measure(tmp_path: Path) -> Any:
    copy = tmp_path / "1.git"

    def git(*args: str, said: bytes = b"") -> str:
        done = subprocess.run(
            ["git", f"--git-dir={copy}", *args], input=said, capture_output=True, check=True
        )
        return done.stdout.decode().strip()

    def read(files: list[File]) -> dict[str, Any]:
        git("init", "-q", "--bare")
        (copy / "mark").write_text("a" * 32)
        git("fast-import", "--quiet", "--force", said=_stream(files))
        commit = git("rev-parse", "refs/heads/main")
        done = subprocess.run(
            [sys.executable, "-c", CHILD, commit, str(tmp_path)],
            capture_output=True, text=True, check=True, timeout=200,
            env=os.environ | {"PYTHONPATH": PLATFORM},
        )  # fmt: skip
        found: dict[str, Any] = json.loads(done.stdout)
        print({key: found[key] for key in ("reason", "peak", "cpu")})
        return found

    return read


def deep(start: str, levels: int = 1000, width: int = 200) -> str:
    return "/".join([start + "d" * (width - len(start))] * levels)


def modules(folders: list[str], manifest: bytes = b"{}") -> list[File]:
    return [
        ("100644", f"{folder}/{name}", data)
        for folder in folders
        for name, data in (("__init__.py", b""), ("__manifest__.py", manifest))
    ]


def test_deep_links_are_named_and_take_little_memory(measure: Any) -> None:
    links = [("120000", deep(str(one)) + "/l", b"../" * 1000 + b"m") for one in range(3)]
    found = measure(MODULE + links)
    assert found["kinds"] == ["deep_path", "name"]  # deeper than a server takes, too
    assert found["peak"] < 100 and found["cpu"] < 10


@pytest.mark.parametrize(
    "target",
    [
        lambda one: b"%08d" % one + b"x" * 4080,  # long targets
        lambda one: b"../outside",  # each a problem
        lambda one: b"m",
    ],
    ids=["long", "outside", "short"],
)
def test_more_links_than_any_repository_has_are_counted_not_followed(
    measure: Any, target: Any
) -> None:
    found = measure(MODULE + [("120000", f"l{one}", target(one)) for one in range(20_000)])
    assert (found["reason"], found["links"], found["followed"]) == ("", 20_000, 0)
    assert found["peak"] < 100 and found["cpu"] < 10


def test_long_link_targets_of_few_links_have_an_end_in_total(measure: Any) -> None:
    links = [("120000", f"l{one}", b"%08d" % one + b"x" * 4000) for one in range(9000)]
    found = measure(MODULE + links)
    assert (found["reason"], found["followed"]) == ("", 0)
    assert found["link_bytes"] > 8 * MB
    assert found["peak"] < 100


def test_folders_above_links_and_modules_are_kept_only_up_to_a_total(measure: Any) -> None:
    ways = [("120000", f"{one}/" + "a/" * 240 + "l", b"../" * 241 + b"m") for one in range(2000)]
    found = measure(MODULE + ways)
    assert found["reason"] == "contents"
    assert found["peak"] < 100 and found["cpu"] < 10
    found = measure(MODULE + modules([f"{one}/" + "a/" * 240 + "m" for one in range(2000)]))
    assert found["reason"] == "contents"
    assert found["peak"] < 100 and found["cpu"] < 10


def test_modules_in_modules_at_any_depth_take_little_memory(measure: Any) -> None:
    inner = [f"m/{one}/" + "a/" * 1500 + "m" for one in range(300)]
    found = measure(MODULE + modules(inner))
    assert found["peak"] < 100 and found["cpu"] < 10


@pytest.mark.parametrize(("count", "reason"), [(215_000, ""), (240_000, "contents")])
def test_the_largest_list_of_files_has_a_known_cost(measure: Any, count: int, reason: str) -> None:
    """Just below 16 MB of list, and just above."""
    found = measure([("100644", f"m/{one // 500}/{one:06d}", b"") for one in range(count)])
    assert found["reason"] == reason
    assert found["peak"] < 150 and found["cpu"] < 30


@pytest.mark.parametrize(
    "files",
    [
        # Each link leads on to the next, so each round of looking would find one more.
        [("120000", "m/l", b"../d04000")]
        + [("120000", f"d{one:05d}/l", f"../d{one - 1:05d}".encode()) for one in range(1, 4001)],
        [("120000", "z/l", b"../d00000")]
        + [("120000", f"d{one:05d}/l", f"../d{one + 1:05d}".encode()) for one in range(4000)],
    ],
    ids=["reached", "holding"],
)
def test_links_that_lead_on_to_each_other_cost_no_round_each(measure: Any, files: Any) -> None:
    start = MODULE + [("100644", "d04000/m/__init__.py", b"")]
    found = measure(start + [("100644", "d04000/m/__manifest__.py", b"{}")] + files)
    assert found["cpu"] < 3 and found["peak"] < 100


def test_what_all_ways_walk_has_an_end(measure: Any) -> None:
    # Each target goes down and up again, and leads on: short ways, but long to walk.
    chain = [("120000", f"c{one}", b"a/" * 800 + b"../" * 800 + f"c{one + 1}".encode())
             for one in range(39)]  # fmt: skip
    again = [("120000", f"l{one}", b"c0") for one in range(3000)]
    found = measure(MODULE + chain + again)
    assert found["reason"] == "contents"
    assert found["cpu"] < 20 and found["peak"] < 100


def test_the_path_of_a_submodule_that_links_lead_to_is_held_to_the_same_length(
    measure: Any,
) -> None:
    far = deep("s", levels=20)  # some 4,000 characters
    files = [("160000", far, b"c" * 40), ("120000", "to", far.encode())]
    found = measure(MODULE + files + [("120000", f"l{one}", b"to") for one in range(9000)])
    assert found["reason"] == "contents"  # one problem for each link
    assert found["peak"] < 100 and found["cpu"] < 10


def test_a_pointer_in_place_of_an_extension_stops_a_deploy(measure: Any) -> None:
    pointer = b"version https://git-lfs.github.com/spec/v1\noid sha256:" + b"a" * 64 + b"\n"
    found = measure([*MODULE, ("100644", "m/x.so", pointer)])
    assert found["kinds"] == ["extension", "lfs"]


def submodules(count: int) -> list[File]:
    text = "".join(f'[submodule "{one}"]\npath=s{one}\nurl=../b\n' for one in range(count))
    links = [("160000", f"s{one}", b"c" * 40) for one in range(count)]
    return [("100644", ".gitmodules", text.encode()), *links]


def test_a_commit_has_at_most_200_submodules(measure: Any) -> None:
    assert measure(submodules(200))["submodules"] == 200
    found = measure(submodules(201))
    assert found["reason"] == "contents"


def test_what_all_manifests_say_has_an_end(measure: Any) -> None:
    names = ",".join(["'ab'"] * 500)
    needs = f"{{'python':[{names}],'bin':[{names}]}}"
    files = []
    for one in range(1000):  # each its own file, so that each is read
        body = f"{{'version':'{one}','depends':[{names}],'external_dependencies':{needs}}}"
        files += modules([f"m{one}"], body.encode())
    found = measure(files)
    assert found["reason"] == "contents"
    assert found["peak"] < 100


def test_a_submodule_with_two_addresses_has_no_clear_address(measure: Any) -> None:
    text = (
        '[submodule "x"]\n\tpath = x\n\turl = https://example.com/a/b\n'
        "\turl = https://github.com/OCA/web\n"
        '[submodule "y"]\n\tpath = y\n\tpath = z\n\turl = https://github.com/OCA/web\n'
    )
    files = [("160000", one, b"c" * 40) for one in ("x", "y", "z")]
    found = measure([("100644", ".gitmodules", text.encode()), *files])
    assert found["kinds"] == ["submodule_address"]
    assert found["submodules"] == 0


def test_a_compiled_extension_is_named(measure: Any) -> None:
    extension = ("100644", "m/models.cpython-312-x86_64-linux-gnu.so", b"\x7fELF")
    assert measure([*MODULE, extension])["kinds"] == ["extension"]


def _reader_that_is(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, program: str) -> None:
    made = tmp_path / "reader.py"
    made.write_text(program)
    monkeypatch.setattr(manifests, "__file__", str(made))


def test_a_reader_that_the_kernel_ended_says_nothing_about_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reader_that_is(
        tmp_path, monkeypatch, "import os, signal\nos.read(0, 1)\nos.kill(os.getpid(), 9)\n"
    )
    with contents.Reader(tmp_path, time.monotonic() + 30) as reader:
        with pytest.raises(Refused) as refused:
            reader.read("manifest", b"{}")
    assert refused.value.reason == "failed"


def test_a_reader_that_ends_by_itself_leaves_the_file_unread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reader_that_is(tmp_path, monkeypatch, "import os\nos.read(0, 1)\n")
    with contents.Reader(tmp_path, time.monotonic() + 30) as reader:
        assert reader.read("manifest", b"{}") is None


def test_the_length_a_reader_names_is_not_believed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    program = "import os, time\nos.read(0, 1)\nos.write(0, b'\\xff' * 4)\ntime.sleep(60)\n"
    _reader_that_is(tmp_path, monkeypatch, program)
    with contents.Reader(tmp_path, time.monotonic() + 30) as reader:
        assert reader.read("manifest", b"{}") is None


def test_a_reader_that_runs_past_the_calls_time_is_the_calls_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reader_that_is(tmp_path, monkeypatch, "import time\ntime.sleep(60)\n")
    with contents.Reader(tmp_path, time.monotonic() + 1) as reader:
        with pytest.raises(Refused) as refused:
            reader.read("manifest", b"{}")
    assert refused.value.reason == "time"


def test_a_reader_that_did_not_answer_in_time_says_nothing_about_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reader ends itself after its seconds, so silence past twice that is the machine's."""
    _reader_that_is(tmp_path, monkeypatch, "import time\ntime.sleep(60)\n")
    monkeypatch.setattr(manifests, "SECONDS", 0.5)
    with contents.Reader(tmp_path, time.monotonic() + 30) as reader:
        with pytest.raises(Refused) as refused:
            reader.read("manifest", b"{}")
    assert refused.value.reason == "failed"


def test_a_gitmodules_that_git_cannot_read_gives_no_address(measure: Any) -> None:
    files = [("100644", ".gitmodules", b'[submodule "x\n'), ("160000", "x", b"c" * 40)]
    assert measure(files)["kinds"] == ["submodule_address"]


def test_git_that_was_ended_says_nothing_about_gitmodules(tmp_path: Path) -> None:
    class Ended:
        def run(self, *_: str, **__: Any) -> bytes:
            raise Refused("failed")

    commit = contents.Commit.__new__(contents.Commit)
    commit.git, commit.where = Ended(), ""  # type: ignore[assignment]
    entry = tree.Entry("100644", "c" * 40, 10)
    commit.tree = type("Listed", (), {"entries": {".gitmodules": entry}})()
    with pytest.raises(Refused) as refused:
        commit._addresses()
    assert refused.value.reason == "failed"


def test_the_process_of_a_call_is_ended_before_others_when_memory_runs_out(tmp_path: Path) -> None:
    mine, theirs = socket.socketpair()
    with mine, theirs:
        process = subprocess.Popen(
            [sys.executable, "-m", "source.git_service.one_call", "--store", str(tmp_path)],
            stdin=theirs.fileno(), env=os.environ | {"PYTHONPATH": PLATFORM},
        )  # fmt: skip
        score = Path(f"/proc/{process.pid}/oom_score_adj")
        try:
            end = time.monotonic() + 20
            while score.read_text() != "1000\n" and time.monotonic() < end:
                time.sleep(0.1)
            assert score.read_text() == "1000\n"
        finally:
            process.send_signal(signal.SIGKILL)
            process.wait()
