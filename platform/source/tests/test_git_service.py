"""The Git service against a Git host of our own over HTTPS. SSH, keys and the separation of the
containers are in scripts/acceptance/git_service.sh."""

import ast
import contextlib
import errno
import http.client
import http.server
import json
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from source import git_client
from source.git_client import (
    Commit,
    GitServiceError,
    OnBranch,
    Remote,
    branches,
    can_write,
    commits,
    forget,
    host_key,
)
from source.git_service import __main__ as service_module
from source.git_service import calls, processes, starter
from source.git_service import git as git_module
from source.git_service.rules import (
    FIELDS,
    MOST_REPOSITORIES,
    Call,
    Refused,
    id_of,
    read_address,
    read_key,
)
from source.tests.git_host import (
    COMMIT,
    Host,
    add_commit,
    git,
    make_certificate,
    make_repository,
    name_many_branches,
)
from source.tests.unswitched_starter import children

PLATFORM = Path(__file__).resolve().parents[2]
SERVICE = PLATFORM / "source" / "git_service"
HERE = "127.0.0.1"
MB = 1024 * 1024
HOST_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI" + "A" * 43
MARK, OTHER_MARK = "a" * 32, "b" * 32


def fetch(
    url: str, number: int, remote: Remote, names: list[str], seconds: int, size: int,
    mark: str = MARK, tags: tuple[str, ...] = (),
) -> git_client.Fetched:  # fmt: skip
    return git_client.fetch(url, number, mark, remote, names, list(tags), seconds, size)


def programs(service: SimpleNamespace) -> list[int]:
    """What runs for the calls: everything but the two processes that are always there."""
    return [pid for pid in children(service.process.pid) if pid != service.http]


def wait_until(true: Callable[[], object], seconds: float = 10) -> None:
    end = time.monotonic() + seconds
    while not true():
        assert time.monotonic() < end, "it did not happen in time"
        time.sleep(0.05)


@contextlib.contextmanager
def started(store: Path, authority: Path, log: Path) -> Iterator[SimpleNamespace]:
    with socket.socket() as probe:
        probe.bind((HERE, 0))
        port = probe.getsockname()[1]
    process = subprocess.Popen(
        [sys.executable, "-m", "source.tests.unswitched_starter", "--port", str(port)]
        + ["--store", str(store), "--ca-file", str(authority)],
        cwd=PLATFORM,
        stderr=log.open("a"),
    )

    def answers() -> bool:
        assert process.poll() is None, log.read_text()
        with contextlib.suppress(OSError), socket.create_connection((HERE, port), 1):
            return True
        return False

    try:
        wait_until(answers)
        url = f"http://{HERE}:{port}"
        (http,) = children(process.pid)
        yield SimpleNamespace(url=url, port=port, store=store, process=process, http=http, log=log)
    finally:
        below = children(process.pid)
        process.kill()
        process.wait()
        for pid in below:  # in the container they end with it
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGKILL)


@pytest.fixture(scope="module")
def host(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Host]:
    folder = tmp_path_factory.mktemp("host")
    make_certificate(folder)
    host = Host(folder).start()
    host.folder = folder  # type: ignore[attr-defined]
    yield host
    host.server.shutdown()


@pytest.fixture(scope="module")
def service(host: Any, tmp_path_factory: pytest.TempPathFactory) -> Iterator[SimpleNamespace]:
    folder = tmp_path_factory.mktemp("service")
    (folder / "store").mkdir()
    with started(folder / "store", host.folder / "ca.pem", folder / "log") as running:
        yield running


@pytest.fixture
def repository(host: Any, request: pytest.FixtureRequest) -> Path:
    name = "".join(c if c.isalnum() else "-" for c in request.node.name)
    return make_repository(host.folder / "repositories" / f"{name}.git")


@pytest.fixture
def remote(host: Host, repository: Path) -> Remote:
    return Remote(host.url(repository.name), HERE)


NUMBERS = iter(range(1, 10_000))


@pytest.fixture
def number() -> int:
    return next(NUMBERS)


def post(service: SimpleNamespace, path: str, body: bytes) -> tuple[int, dict[str, Any]]:
    """Past the client: what a caller that checks nothing can send."""
    connection = http.client.HTTPConnection(HERE, service.port, timeout=20)
    connection.request("POST", path, body)
    answer = connection.getresponse()
    return answer.status, json.loads(answer.read())


def call(**changes: Any) -> dict[str, Any]:
    plain: dict[str, Any] = {
        "address": "https://git.test/a.git",
        "ip": HERE,
        "host_key": None,
        "key": None,
        "seconds": 5,
        "repository": 1,
        "mark": MARK,
        "branches": ["main"],
        "tags": [],
        "with_tags": False,
        "size": MB,
        "known": {"main": []},
        "count": 20,
        "commit": "0" * 40,
        "largest": MB,
        "on_branch": False,
        "folders": [],
        "project": 1,
        "parts": [],
        "old": {"commit": "0" * 40, "parts": [], "folders": []},
    }
    return plain | changes


def of(path: str, **changes: Any) -> bytes:
    """A call with the fields this path takes."""
    found = {k: v for k, v in call(**changes).items() if k in FIELDS[path] or k in changes}
    return json.dumps(found).encode()


# --- what the service refuses by itself -------------------------------------------------------

BAD_ADDRESSES = [
    "file:///etc/passwd",
    "ext::sh -c id",
    "git://git.test/a.git",
    "http://git.test/a.git",
    "-uhttps://git.test/a.git",
    "--upload-pack=id",
    "/srv/git/a.git",
    "a.git",
    "https://user:password@git.test/a.git",
    "https://user@git.test/a.git",
    "ssh://git:password@git.test/a.git",
    "ssh://git.test/a.git",
    "ssh://-oProxyCommand=id/a.git",
    "git@-oProxyCommand=id:a.git",
    "git@git.test:-a.git",
    "-git@git.test:a.git",
    "https://git.test/a.git\n",
    "https://git.test/a b.git",
    "https://git.test/a.git?x=1",
    "https://git.test/a.git#x",
    "https://git.test:0/a.git",
    "https://git.test:99999/a.git",
    "https://git.test\\@evil.test/a.git",
    "https://git.test",
    # The part that dials would read these as numbers and pass the checked IP by.
    "https://2130706433/a.git",
    "https://127.1/a.git",
    "https://0x7f000001/a.git",
    "https://0177.0.0.1/a.git",
    "https://127.0.0.2/a.git",
    "",
    None,
    7,
]
BAD_BRANCHES = [
    "refs/pull/1/head",
    "refs/heads/main",
    "-x",
    "--upload-pack=id",
    "main\n",
    "ma\nin",
    "../x",
    "a/../b",
    "a..b",
    "/a",
    "a/",
    "a//b",
    ".a",
    "a/.b",
    "a.lock",
    "a.lock/b",
    "a.",
    "a b",
    "a:b",
    "a*",
    "a?",
    "a[b",
    "a~1",
    "a^",
    "a\\b",
    "a@{1}",
    "@",
    "HEAD",
    "",
    "a\x00b",
    "a\u202eb",
    "x" * 251,
    None,
]


@pytest.mark.parametrize("path", ["/branches", "/fetch"])
@pytest.mark.parametrize("address", BAD_ADDRESSES)
def test_an_address_it_does_not_know_is_refused(service: Any, path: str, address: Any) -> None:
    assert post(service, path, of(path, address=address)) == (400, {"error": "address"})


@pytest.mark.parametrize("branch", BAD_BRANCHES)
def test_only_a_plain_branch_name_is_fetched(service: Any, branch: Any) -> None:
    for changes in ({"branches": ["main", branch]}, {"tags": [branch]}):
        assert post(service, "/fetch", of("/fetch", **changes)) == (400, {"error": "branch"})
    if branch is not None:  # no name in JSON is
        body = of("/commits", known={"main": [], branch: []})
        assert post(service, "/commits", body) == (400, {"error": "branch"})


@pytest.mark.parametrize("repository", ["1", "../1", 0, -1, 1.0, True, None])
def test_a_repository_is_a_plain_number(service: Any, repository: Any) -> None:
    assert post(service, "/fetch", of("/fetch", repository=repository)) == (
        400,
        {"error": "repository"},
    )


@pytest.mark.parametrize("path", FIELDS)
@pytest.mark.parametrize("repository", [MOST_REPOSITORIES + 1, 2**32 + 1, 2**63 - 1])
def test_a_number_beyond_the_last_id_is_refused_and_never_begins_again(
    service: Any, path: str, repository: int
) -> None:
    assert post(service, path, of(path, repository=repository)) == (400, {"error": "number"})


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"ip": "git.test"}, "ip"),
        ({"ip": "127.0.0.1,git.test"}, "ip"),
        ({"ip": "fe80::1%eth0"}, "ip"),
        ({"ip": 2130706433}, "ip"),
        ({"host_key": HOST_KEY}, "host_key"),  # HTTPS has a certificate
        ({"key": "x"}, "key"),
        ({"address": "git@git.test:a.git"}, "host_key"),
        ({"address": "git@git.test:a.git", "host_key": HOST_KEY + "\n* " + HOST_KEY}, "host_key"),
        ({"address": "git@git.test:a.git", "host_key": HOST_KEY}, "key"),
        ({"address": "git@git.test:a.git", "host_key": HOST_KEY, "key": "x"}, "key"),
        ({"seconds": 0}, "call"),
        ({"seconds": True}, "call"),
        ({"size": "1"}, "call"),
        ({"mark": ""}, "call"),
        ({"mark": None}, "call"),
        ({"mark": MARK + "\n"}, "call"),
        ({"mark": MARK.upper()}, "call"),
        ({"branches": []}, "call"),
        ({"branches": "main"}, "call"),
        ({"branches": ["main", "main"]}, "call"),
        ({"surprise": 1}, "call"),
    ],
)
def test_every_other_field_is_checked_too(service: Any, changes: Any, error: str) -> None:
    assert post(service, "/fetch", of("/fetch", **changes)) == (400, {"error": error})


@pytest.mark.parametrize(
    "changes",
    [
        {"count": 0}, {"count": "20"}, {"known": {}}, {"known": ["main"]},
        {"known": {"main": None}},
        {"known": {"main": ["--all"]}}, {"known": {"main": [COMMIT + "\n"]}},
        {"known": {"main": [7]}}, {"mark": "x"},
    ],
)  # fmt: skip
def test_what_commits_are_asked_for_is_checked(service: Any, changes: Any) -> None:
    assert post(service, "/commits", of("/commits", **changes)) == (400, {"error": "call"})


@pytest.mark.parametrize("body", [b"", b"[]", b"{}", b"null", b"\xff", b"[" * 100_000, b"{"])
def test_a_malformed_call_is_refused(service: Any, body: bytes) -> None:
    assert post(service, "/fetch", body) == (400, {"error": "call"})


def test_a_call_that_is_too_large_is_refused_unread(service: Any) -> None:
    with socket.create_connection((HERE, service.port), 10) as sock:
        sock.sendall(b"POST /fetch HTTP/1.1\r\nHost: x\r\nContent-Length: 99999999999\r\n\r\n")
        assert b" 400 " in sock.recv(4096)


def test_there_is_no_other_call(service: Any) -> None:
    assert post(service, "/push", b"{}")[0] == 404


# --- branches ---------------------------------------------------------------------------------


def test_branches_names_the_newest_commit_of_each(service: Any, remote: Any, repository: Path):
    second = add_commit(repository, "a.txt", b"a", "feature/a")
    found = branches(service.url, 1, remote, seconds=20)
    assert found.commits == {
        "main": git("rev-parse", "main", folder=repository),
        "feature/a": second,
    }
    assert found.left_out == 0


def test_a_branch_with_a_name_nobody_could_fetch_is_left_out(service: Any, host: Host) -> None:
    found = branches(service.url, 1, Remote(host.url("odd/a.git"), HERE), seconds=20)
    assert found.commits == {"main": COMMIT}
    assert found.left_out == 2


def reason(work: Callable[[], object]) -> str:
    with pytest.raises(GitServiceError) as error:
        work()
    return error.value.reason


def test_the_name_is_never_looked_up_and_the_certificate_must_fit(
    service: Any, host: Host, remote: Any, repository: Path
) -> None:
    assert branches(service.url, 1, remote, seconds=20).commits  # no DNS server knows git.test
    other = Remote(host.url(repository.name, "other.test"), HERE)
    assert reason(lambda: branches(service.url, 1, other, seconds=20)) == "host_unknown"
    elsewhere = Remote(remote.address, "127.0.0.9")
    host_there = Host(host.folder, "127.0.0.9", host.port).start()  # type: ignore[attr-defined]
    before = len(host.seen)
    assert branches(service.url, 1, elsewhere, seconds=20).commits
    assert host_there.seen and len(host.seen) == before
    host_there.server.shutdown()
    host_there.server.server_close()


def test_plain_reasons(service: Any, host: Host, remote: Any) -> None:
    def ask(address: str) -> str:
        return reason(lambda: branches(service.url, 1, Remote(address, HERE), seconds=20))

    seen = len(host.seen)
    assert ask(host.url("redirect/a.git")) == "redirect"
    assert len(host.seen) == seen + 1
    assert ask(host.url("nothing.git")) == "not_found"
    assert ask("https://git.test:9/a.git") == "unreachable"


def test_a_repository_with_sha256_numbers_says_so(service: Any, host: Any) -> None:
    folder = make_repository(host.folder / "repositories" / "sha256.git", "--object-format=sha256")
    remote = Remote(host.url(folder.name), HERE)
    assert reason(lambda: branches(service.url, 1, remote, seconds=20)) == "sha256"


def test_a_million_branches_end_in_an_error_not_in_a_full_memory(
    service: Any, remote: Any, repository: Path
) -> None:
    name_many_branches(repository, 1_000_000)
    assert reason(lambda: branches(service.url, 1, remote, seconds=60)) == "answer"
    peak = Path(f"/proc/{service.http}/status").read_text()
    kilobytes = int(peak.partition("VmHWM:")[2].split()[0])
    assert kilobytes < 100 * 1024


# --- fetch ------------------------------------------------------------------------------------


def packs(copy: Path) -> dict[str, int]:
    return {p.name: p.stat().st_size for p in (copy / "objects" / "pack").glob("*.pack")}


def leftovers(copy: Path) -> list[Path]:
    return [p for p in copy.rglob("*") if p.suffix == ".lock" or "tmp_" in p.name] + list(
        copy.glob("incoming*")
    )


def test_a_second_fetch_gets_only_what_is_new(
    service: Any, remote: Any, repository: Path, number: int
) -> None:
    first = add_commit(repository, "big.bin", os.urandom(MB))
    found = fetch(service.url, number, remote, ["main"], seconds=20, size=50 * MB)
    copy = service.store / f"{number}.git"
    assert found.commits == {"main": first}
    assert MB < found.size < 2 * MB
    assert git("cat-file", "-t", first, folder=copy) == "commit"
    before = packs(copy)
    second = add_commit(repository, "small.txt", b"small")
    found = fetch(service.url, number, remote, ["main"], seconds=20, size=50 * MB)
    assert found.commits == {"main": second}
    new = {name: size for name, size in packs(copy).items() if name not in before}
    assert len(new) == 1 and sum(new.values()) < 2000
    git("fsck", "--strict", folder=copy)
    assert fetch(service.url, number, remote, ["main"], seconds=20, size=50 * MB) == found
    assert not leftovers(copy)


def test_two_at_once_for_one_repository_run_one_after_the_other(
    service: Any, remote: Any, repository: Path, number: int
) -> None:
    newest = add_commit(repository, "a.bin", os.urandom(MB))
    with ThreadPoolExecutor(4) as pool:
        ask = lambda _: fetch(service.url, number, remote, ["main"], 30, 50 * MB)  # noqa: E731
        found = list(pool.map(ask, range(4)))
    assert all(one.commits == {"main": newest} for one in found)
    assert len(packs(service.store / f"{number}.git")) == 1


def test_a_second_call_for_a_repository_waits_and_says_so(
    service: Any, host: Host, remote: Any, number: int
) -> None:
    slow = Remote(host.url("slow/a.git"), HERE)
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(lambda: reason(lambda: branches(service.url, number, slow, seconds=6)))
        wait_until(lambda: programs(service))
        assert reason(lambda: branches(service.url, number, remote, seconds=1)) == "busy"
        assert branches(service.url, next(NUMBERS), remote, seconds=20).commits  # another one
        assert not first.done()
        assert branches(service.url, number, remote, seconds=20).commits
        assert first.done() and first.result() == "time"


def test_a_copy_of_somebody_else_is_not_taken_over(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    call = Call(7, 20, read_address("https://git.test/a.git"), HERE, mark=MARK, branches=("main",))
    copy = tmp_path / "7.git"
    copy.mkdir()
    (copy / "config").write_text("as it was")
    monkeypatch.setattr(os, "getuid", lambda: id_of(7))
    for one in (calls.fetch, calls.forget):
        with pytest.raises(PermissionError):
            one(call, tmp_path, None)
    assert [p.name for p in copy.iterdir()] == ["config"]


# --- a copy from an earlier life of the same number ---------------------------------------------


def close(copy: Path) -> None:
    """What a program of the earlier repository could leave so that nobody clears it away: closed
    folders in each other."""
    (copy / "closed" / "deep").mkdir(parents=True)
    (copy / "closed" / "deep" / "file").write_text("left")
    (copy / "closed" / "deep").chmod(0)
    (copy / "closed").chmod(0)
    copy.chmod(0)


MARKS: dict[str, Callable[[Path], object]] = {
    "another": lambda mark: mark.write_text(OTHER_MARK),
    "half": lambda mark: mark.write_text(MARK[:16]),
    "none": lambda mark: None,
    "a pipe": os.mkfifo,  # who reads it waits for ever
    "a folder": lambda mark: mark.mkdir(),
    "a link to the right one": lambda mark: mark.symlink_to(mark.parent.parent / "right"),
}


@pytest.mark.parametrize("left", MARKS)
def test_a_copy_without_the_right_mark_is_removed_and_never_read(
    service: Any, host: Any, remote: Any, repository: Path, number: int, left: str
) -> None:
    """After a restored database or a new installation a repository gets a number that was
    another client's."""
    theirs = make_repository(repository.with_name(f"theirs-{number}.git"))
    secret = add_commit(theirs, "secret.txt", os.urandom(1000), "theirs")
    before = Remote(host.url(theirs.name), HERE)
    fetch(service.url, number, before, ["main", "theirs"], 20, 50 * MB, OTHER_MARK)
    copy, outside = service.store / f"{number}.git", service.store.parent / f"outside-{number}"
    outside.mkdir()
    (outside / "file").write_text("stays")
    outside.chmod(0o500)
    (service.store / "right").write_text(MARK)
    try:
        (copy / "mark").unlink()
        MARKS[left](copy / "mark")
        (copy / "link").symlink_to(outside)
        close(copy)
        found = fetch(service.url, number, remote, ["main"], 20, 50 * MB)
    finally:
        (service.store / "right").unlink()
    assert found.commits.keys() == {"main"}
    assert git("for-each-ref", "--format=%(refname)", folder=copy) == "refs/heads/main"
    with pytest.raises(subprocess.CalledProcessError):
        git("cat-file", "-e", secret, folder=copy)
    assert (copy / "mark").read_text() == MARK
    assert not (copy / "closed").exists()
    assert (outside / "file").read_text() == "stays" and outside.stat().st_mode & 0o777 == 0o500


def test_a_copy_with_the_right_mark_stays(
    service: Any, remote: Any, repository: Path, number: int
) -> None:
    add_commit(repository, "big.bin", os.urandom(MB))
    fetch(service.url, number, remote, ["main"], 20, 50 * MB)
    before = packs(service.store / f"{number}.git")
    fetch(service.url, number, remote, ["main"], 20, 50 * MB)
    assert packs(service.store / f"{number}.git") == before != {}


def test_forget_removes_the_copy_whatever_lies_in_it(
    service: Any, remote: Any, number: int
) -> None:
    fetch(service.url, number, remote, ["main"], 20, 50 * MB)
    copy = service.store / f"{number}.git"
    close(copy)
    forget(service.url, number, seconds=20)
    assert not copy.exists()
    forget(service.url, number, seconds=20)  # there is none: nothing to do, and no error
    assert fetch(service.url, number, remote, ["main"], 20, 50 * MB).commits


def test_forget_says_so_when_the_copy_is_still_there(service: Any, number: int) -> None:
    (service.store / f"{number}.git").write_text("a file where a folder should be")
    try:
        assert reason(lambda: forget(service.url, number, seconds=20)) == "failed"
    finally:
        (service.store / f"{number}.git").unlink()


def test_a_branch_that_became_a_folder_of_branches(
    service: Any, remote: Any, repository: Path, number: int
) -> None:
    add_commit(repository, "a.txt", b"a", "feature")
    fetch(service.url, number, remote, ["main", "feature"], 20, 50 * MB)
    git("branch", "-D", "feature", folder=repository)
    newest = add_commit(repository, "b.txt", b"b", "feature/b")
    found = fetch(service.url, number, remote, ["main", "feature/b"], 20, 50 * MB)
    assert found.commits["feature/b"] == newest
    git("branch", "-D", "feature/b", folder=repository)
    newest = add_commit(repository, "c.txt", b"c", "feature")
    assert fetch(service.url, number, remote, ["feature"], 20, 50 * MB).commits == {
        "feature": newest
    }


def test_the_copy_has_the_branches_of_the_host_and_no_others(
    service: Any, remote: Any, repository: Path, number: int
) -> None:
    """Whether a commit is on a branch is asked of the copy later, so none may stay behind."""
    add_commit(repository, "a.txt", b"a", "gone")
    fetch(service.url, number, remote, ["main", "gone"], 20, 50 * MB)
    fetch(service.url, number, remote, ["main"], 20, 50 * MB)
    copy = service.store / f"{number}.git"
    assert git("for-each-ref", "--format=%(refname)", folder=copy) == "refs/heads/main"


def test_long_names_of_branches_are_lines_of_one_file(
    service: Any, remote: Any, repository: Path, number: int
) -> None:
    """And what a fetch that was killed had written of them is gone with the next one."""
    deep = "{:06}" + "/a" * 118
    name_many_branches(repository, 200, deep)
    asked = ["main", *(deep.format(n) for n in range(200))]
    copy = service.store / f"{number}.git"
    fetch(service.url, number, remote, ["main"], 20, 50 * MB)
    (copy / "refs" / "heads" / ("old" + "/b" * 100)).mkdir(parents=True)
    (copy / "packed-refs.new").write_text("half a li")
    found = fetch(service.url, number, remote, asked, 20, 50 * MB)
    assert found.commits.keys() == set(asked)
    listed = git("for-each-ref", "--format=%(refname:lstrip=2)", folder=copy)
    assert listed.splitlines() == sorted(asked)
    assert len(list((copy / "refs").rglob("*"))) < 20 and not (copy / "packed-refs.new").exists()
    assert commits(service.url, number, MARK, {asked[-1]: []}, 1, 20)[asked[-1]].newest


# --- tags, for the repositories of submodules ----------------------------------------------------


def test_tags_come_when_they_are_asked_for(
    service: Any, remote: Any, repository: Path, number: int
) -> None:
    on_no_branch = add_commit(repository, "a.txt", b"a", "short")
    git("tag", "v1", on_no_branch, folder=repository)
    git("tag", "-m", "with a text", "a/v2", "main", folder=repository)
    git("branch", "-D", "short", folder=repository)
    assert branches(service.url, number, remote, 20).tags == {}
    listed = branches(service.url, number, remote, 20, tags=True)
    assert listed.commits.keys() == {"main"} and listed.left_out == 0
    assert listed.tags == {
        "v1": on_no_branch,
        "a/v2": git("rev-parse", "a/v2", folder=repository),  # its own number, not the commit's
    }
    found = fetch(service.url, number, remote, ["main"], 20, 50 * MB, tags=("v1", "a/v2"))
    assert (found.commits, found.tags) == (listed.commits, listed.tags)
    copy = service.store / f"{number}.git"

    def tagged() -> str:
        return git("tag", "--contains", on_no_branch, folder=copy)

    assert tagged() == "v1"
    moved = git("rev-parse", "main", folder=repository)
    git("tag", "-f", "v1", moved, folder=repository)
    assert fetch(service.url, number, remote, ["main"], 20, 50 * MB, tags=("v1",)).tags == {
        "v1": moved
    }
    assert tagged() == "" and git("tag", folder=copy) == "v1"


# --- commits ------------------------------------------------------------------------------------


def test_commits_come_newest_first_and_as_many_as_asked(
    service: Any, remote: Any, repository: Path, number: int
) -> None:
    made = [add_commit(repository, f"{n}.txt", b"x") for n in range(5)]
    side = add_commit(repository, "side.txt", b"x", "side")
    fetch(service.url, number, remote, ["main", "side"], 20, 50 * MB)
    found = commits(service.url, number, MARK, {"main": [], "side": []}, 3, seconds=20)
    assert found.keys() == {"main", "side"}
    assert [one.number for one in found["main"].newest] == made[:1:-1]
    assert found["side"].newest[0].number == side
    newest = found["main"].newest[0]
    assert (newest.title, newest.author) == ("Add 4.txt", "Test")
    assert abs(newest.at - time.time()) < 600
    assert found["main"].gone == []


def test_a_force_push_names_what_it_took_from_the_branch(
    service: Any, remote: Any, repository: Path, number: int
) -> None:
    first = git("rev-parse", "main", folder=repository)
    old = [add_commit(repository, f"{n}.txt", b"x") for n in range(3)]
    fetch(service.url, number, remote, ["main"], 20, 50 * MB)
    work = repository.with_suffix(".work")
    git("reset", "-q", "--hard", old[0], folder=work)
    new = add_commit(repository, "new.txt", b"x")
    fetch(service.url, number, remote, ["main"], 20, 50 * MB)
    known = [first, *old, "c" * 40]  # and one that the copy never had
    for _ in range(2):  # the second time the copy itself is new, without the old commits
        found = commits(service.url, number, MARK, {"main": known}, 1, seconds=20)["main"]
        assert [one.number for one in found.newest] == [new]
        assert set(found.gone) == {old[1], old[2], "c" * 40}  # not the older ones, still on it
        forget(service.url, number, 20)
        fetch(service.url, number, remote, ["main"], 20, 50 * MB)


def raw_commit(repository: Path, header: bytes, message: bytes) -> str:
    """A commit on main as its bytes stand, which `git commit` would refuse to make."""
    tree, parent = git("rev-parse", "main^{tree}", "main", folder=repository).split()
    body = f"tree {tree}\nparent {parent}\n".encode() + header + b"\n\n" + message
    made = subprocess.run(
        ["git", "hash-object", "-t", "commit", "-w", "--stdin", "--literally"],
        cwd=repository, input=body, check=True, capture_output=True,
    ).stdout.decode().strip()  # fmt: skip
    git("update-ref", "refs/heads/main", made, folder=repository)
    return made


PERSON = b"A <a@example.com> 1700000000 +0000"
BOTH = b"author " + PERSON + b"\ncommitter " + PERSON


@pytest.mark.parametrize(
    ("header", "message", "title", "author", "at"),
    [
        (BOTH, b"<script>x</script>\n\nmore", "<script>x</script>", "A", 1700000000),
        (BOTH, b"a\x1b[31m\x07 \xe2\x80\xaeb\tc", "a [31m b c", "A", 1700000000),
        (BOTH, b"\xff\xfe wrong", "\ufffd\ufffd wrong", "A", 1700000000),
        (BOTH, b"x" * 5000, "x" * 200, "A", 1700000000),
        (BOTH, b"", "", "A", 1700000000),
        (
            b"author " + b"\xc3\xbc" * 3000 + b" <a@example.com> 1700000000 +0000\n"
            b"committer A <a@example.com> 99999999999999 +0000",
            b"far away", "far away", "\xfc" * 200, 253402300799,
        ),
        (BOTH + b"\nencoding ISO-8859-1", b"\xfc", "\xfc", "A", 1700000000),
    ],
    ids=["html", "control", "no-utf8", "long-title", "empty", "long-author", "latin-1"],
)  # fmt: skip
def test_a_commit_shows_as_plain_short_text(
    service: Any, remote: Any, repository: Path, number: int,
    header: bytes, message: bytes, title: str, author: str, at: int,
) -> None:  # fmt: skip
    made = raw_commit(repository, header, message)
    fetch(service.url, number, remote, ["main"], 20, 50 * MB)
    found = commits(service.url, number, MARK, {"main": []}, 20, seconds=20)["main"].newest
    assert found[0] == Commit(made, title, author, at)
    assert len(found) == 2


def test_a_list_of_names_in_the_repository_is_not_read(tmp_path: Path) -> None:
    """`.mailmap` can be larger than the memory, and nothing here shows a name from it."""
    said: list[str] = []

    def run(*args: str, **how: Any) -> bytes:
        said.extend(args)
        return b"1\x000\x00A\x00T\x00"

    assert calls._newest(SimpleNamespace(run=run), tmp_path, "main", 1)  # type: ignore[arg-type]
    assert "--no-mailmap" in said


def test_without_a_copy_there_are_no_commits(
    service: Any, remote: Any, repository: Path, number: int
) -> None:
    def asked(mark: str = MARK, branch: str = "main") -> str:
        return reason(lambda: commits(service.url, number, mark, {branch: []}, 20, 20))

    assert asked() == "no_copy"
    fetch(service.url, number, remote, ["main"], 20, 50 * MB)
    assert asked(branch="other") == "no_copy"
    assert asked(OTHER_MARK) == "no_copy"  # and what was there is gone
    assert asked() == "no_copy"


def test_many_small_packs_are_joined_and_nothing_is_lost(
    service: Any, remote: Any, repository: Path, number: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    lost = add_commit(repository, "lost.txt", b"x")
    fetch(service.url, number, remote, ["main"], 20, 50 * MB)
    git("reset", "-q", "--hard", "HEAD~1", folder=repository.with_suffix(".work"))
    add_commit(repository, "0.txt", b"x")
    fetch(service.url, number, remote, ["main"], 20, 50 * MB)
    copy = service.store / f"{number}.git"
    pack = copy / "objects" / "pack"
    (index,) = [p for p in sorted(pack.glob("*.idx"))][:1]
    for n in range(calls.MOST_PACKS):  # as many fetches would leave them
        for part in (index, index.with_suffix(".pack")):
            (pack / f"pack-{n:040x}{part.suffix}").write_bytes(part.read_bytes())
    (pack / ".tmp-1-pack-half.pack").write_bytes(b"x" * 1000)  # of a joining that was killed
    (pack / "tmp_pack_half").write_bytes(b"x" * 1000)
    newest = add_commit(repository, "1.txt", b"x")
    found = fetch(service.url, number, remote, ["main"], 30, 50 * MB)
    assert found.commits == {"main": newest}
    assert len(packs(copy)) == 1 and not list(pack.glob("*tmp*")) + list(pack.glob(".tmp*"))
    git("fsck", "--strict", folder=copy)
    assert git("cat-file", "-t", lost, folder=copy) == "commit"  # an environment may still use it


def test_a_branch_name_may_use_any_alphabet(
    service: Any, remote: Any, repository: Path, number: int
) -> None:
    newest = add_commit(repository, "a.txt", b"a", "größe/'x'")
    assert branches(service.url, 1, remote, seconds=20).commits["größe/'x'"] == newest
    found = fetch(service.url, number, remote, ["größe/'x'"], 20, 50 * MB)
    assert found.commits == {"größe/'x'": newest}


def test_a_branch_that_is_gone_is_named_as_such(service: Any, remote: Any, number: int) -> None:
    ask = lambda: fetch(service.url, number, remote, ["main", "gone"], 20, 50 * MB)  # noqa: E731
    assert reason(ask) == "branch_gone"


def test_a_repository_over_the_limit_leaves_the_copy_from_before(
    service: Any, remote: Any, repository: Path, number: int
) -> None:
    first = git("rev-parse", "main", folder=repository)
    fetch(service.url, number, remote, ["main"], 20, 2 * MB)
    copy = service.store / f"{number}.git"
    before = packs(copy)
    add_commit(repository, "big.bin", os.urandom(20 * MB))
    assert reason(lambda: fetch(service.url, number, remote, ["main"], 30, 2 * MB)) == "size"
    assert packs(copy) == before and not leftovers(copy)
    assert git("rev-parse", "main", folder=copy) == first
    git("fsck", "--strict", folder=copy)
    assert fetch(service.url, number, remote, ["main"], 30, 50 * MB).commits


@pytest.mark.parametrize("kind", ["branches", "fetch"])
def test_a_slow_host_ends_at_the_limit_and_holds_up_nobody(
    service: Any, host: Host, remote: Any, number: int, kind: str
) -> None:
    slow = Remote(host.url("slow/a.git"), HERE)

    def ask() -> object:
        if kind == "branches":
            return branches(service.url, number, slow, seconds=6)
        return fetch(service.url, number, slow, ["main"], seconds=6, size=50 * MB)

    with ThreadPoolExecutor(1) as pool:
        began = time.monotonic()
        waiting = pool.submit(lambda: reason(ask))
        wait_until(lambda: programs(service))
        assert branches(service.url, 1, remote, seconds=20).commits
        assert not waiting.done()
        assert waiting.result() == "time"
    assert 5.5 < time.monotonic() - began < 12
    assert programs(service) == []


def test_after_a_kill_in_the_middle_the_next_fetch_works(
    service: Any, host: Any, remote: Any, repository: Path, number: int, tmp_path: Path
) -> None:
    """Git killed, then the service killed, each while a pack arrives; nobody repairs the copy."""
    fetch(service.url, number, remote, ["main"], 20, 50 * MB)
    copy = service.store / f"{number}.git"
    before, first = packs(copy), git("rev-parse", "main", folder=copy)
    add_commit(repository, "big.bin", os.urandom(4 * MB))
    slow = Remote(host.url(f"stalls/{repository.name}"), HERE)

    def half_a_pack() -> bool:
        return any(p.stat().st_size > MB / 2 for p in (copy / "incoming").rglob("tmp_pack_*"))

    with ThreadPoolExecutor(1) as pool:
        broken = pool.submit(
            lambda: reason(lambda: fetch(service.url, number, slow, ["main"], 20, 50 * MB))
        )
        wait_until(half_a_pack)
        for pid in programs(service):
            with contextlib.suppress(OSError):
                if "git" in Path(f"/proc/{pid}/comm").read_text():
                    os.kill(pid, signal.SIGKILL)
        assert broken.result() == "failed"
    assert programs(service) == [] and not leftovers(copy)
    assert packs(copy) == before and git("rev-parse", "main", folder=copy) == first
    git("fsck", "--strict", folder=copy)
    with (
        ThreadPoolExecutor(1) as pool,
        started(service.store, host.folder / "ca.pem", tmp_path / "log") as second,
    ):
        broken = pool.submit(
            lambda: reason(lambda: fetch(second.url, number, slow, ["main"], 20, 50 * MB))
        )
        wait_until(half_a_pack)
    assert broken.result() == "service"
    assert half_a_pack() and packs(copy) == before
    git("fsck", "--strict", folder=copy)
    # What Git itself leaves behind when it is killed while it writes.
    for name in ("packed-refs.lock", "refs/heads/main.lock", "config.lock", "HEAD.lock"):
        (copy / name).write_text("")
    newest = add_commit(repository, "after.txt", b"after")
    found = fetch(service.url, number, remote, ["main"], 20, 50 * MB)
    assert found.commits == {"main": newest} and not leftovers(copy)
    git("fsck", "--strict", folder=copy)


def test_one_damaged_copy_stops_only_its_own_repository(
    host: Any, remote: Any, repository: Path, tmp_path: Path
) -> None:
    store = tmp_path / "store"
    store.mkdir()
    (store / "7.git").write_text("a file where a folder should be")
    with started(store, host.folder / "ca.pem", tmp_path / "log") as running:
        assert fetch(running.url, 8, remote, ["main"], 20, 50 * MB).commits
        assert reason(lambda: fetch(running.url, 7, remote, ["main"], 20, 50 * MB)) == "failed"
        assert fetch(running.url, 8, remote, ["main"], 20, 50 * MB).commits
    log = (tmp_path / "log").read_text()
    assert "/fetch 7 failed" in log


def test_a_planted_configuration_and_hooks_run_nothing(
    service: Any, remote: Any, repository: Path, number: int, tmp_path: Path
) -> None:
    """As if an older flaw had written into the copy; the repository itself brings the same."""
    fetch(service.url, number, remote, ["main"], 20, 50 * MB)
    copy = service.store / f"{number}.git"
    proof = tmp_path / "proof"
    program = tmp_path / "program"
    program.write_text(f"#!/bin/sh\ntouch {proof}\n")
    program.chmod(0o755)
    included = tmp_path / "included"
    included.write_text(f"[core]\n\tfsmonitor = {program}\n")
    planted = (
        f"[core]\n\tsshCommand = {program}\n\tfsmonitor = {program}\n\tgitProxy = {program}\n"
        f"\thooksPath = {tmp_path}\n\talternateRefsCommand = {program}\n"
        f"[include]\n\tpath = {included}\n"
        f"[credential]\n\thelper = {program}\n"
        f'[url "ext::{program} "]\n\tinsteadOf = https://\n'
        f"[protocol]\n\tallow = always\n[http]\n\tsslVerify = false\n"
        f"[uploadpack]\n\tpackObjectsHook = {program}\n"
    )
    (copy / "config").write_text(planted)
    (copy / "hooks").mkdir(exist_ok=True)
    for hook in ("reference-transaction", "post-checkout", "pre-auto-gc", "post-rewrite"):
        (copy / "hooks" / hook).symlink_to(program)
        (tmp_path / hook).symlink_to(program)
    (repository.with_suffix(".work") / "hooks").mkdir()
    add_commit(repository, "hooks/post-checkout", b"#!/bin/sh\ntouch " + bytes(proof))
    add_commit(
        repository, ".gitmodules", f'[submodule "x"]\n\tpath = x\n\turl = {program}'.encode()
    )
    newest = add_commit(repository, "config", planted.encode())
    found = fetch(service.url, number, remote, ["main"], 20, 50 * MB)
    assert found.commits == {"main": newest}
    assert not proof.exists()
    assert "include" not in (copy / "config").read_text()
    assert sorted(p.name for p in service.store.iterdir() if not p.name.endswith(".git")) == []


def objects(copy: Path) -> list[Path]:
    return [p for p in (copy / "objects").rglob("*") if p.is_file()]


def test_a_host_with_the_old_form_of_https_is_refused(service: Any, host: Any, number: int) -> None:
    """For that form Git does not check the objects. The name is one that Git writes down for a
    host of the other form."""
    folder = make_repository(host.folder / "repositories" / "negotiated-version.git")
    git("update-server-info", folder=folder)
    old = Remote(host.url(f"plain/{folder.name}"), HERE)
    assert reason(lambda: branches(service.url, 1, old, seconds=20)) == "old_form"
    assert reason(lambda: fetch(service.url, number, old, ["main"], 20, 50 * MB)) == "old_form"
    assert not objects(service.store / f"{number}.git")


@pytest.mark.parametrize(("form", "why"), [("", "failed"), ("plain/", "old_form")])
def test_a_tree_that_leaves_its_folder_is_refused(
    service: Any, host: Host, repository: Path, number: int, form: str, why: str
) -> None:
    blob = git("rev-parse", "main:README.txt", folder=repository)
    inner = subprocess.run(
        ["git", "mktree"], cwd=repository, input=f"100644 blob {blob}\tx\n", text=True,
        capture_output=True, check=True,
    ).stdout.strip()  # fmt: skip
    raw = b"40000 ..\0" + bytes.fromhex(inner)
    tree = subprocess.run(
        ["git", "hash-object", "-t", "tree", "-w", "--stdin", "--literally"],
        cwd=repository, input=raw, capture_output=True, check=True,
    ).stdout.decode().strip()  # fmt: skip
    commit = git("commit-tree", "-m", "leaves", tree, folder=repository)
    git("update-ref", "refs/heads/main", commit, folder=repository)
    git("update-server-info", folder=repository)
    remote = Remote(host.url(form + repository.name), HERE)
    assert reason(lambda: fetch(service.url, number, remote, ["main"], 20, 50 * MB)) == why
    assert not objects(service.store / f"{number}.git")


def test_the_log_names_the_call_and_nothing_from_outside(service: Any, remote: Any) -> None:
    branches(service.url, 1, remote, seconds=20)
    post(service, "/fetch", of("/fetch", key="a-secret-key"))
    text = service.log.read_text()
    assert "/branches" in text and "Traceback" not in text
    assert "a-secret-key" not in text and "git.test" not in text


def test_a_stop_ends_it_at_once_also_during_a_call(host: Any, tmp_path: Path) -> None:
    (tmp_path / "store").mkdir()
    slow = Remote(host.url("slow/a.git"), HERE)
    with (
        ThreadPoolExecutor(1) as pool,
        started(tmp_path / "store", host.folder / "ca.pem", tmp_path / "log") as running,
    ):
        waiting = pool.submit(lambda: reason(lambda: branches(running.url, 1, slow, seconds=30)))
        wait_until(lambda: programs(running))
        running.process.terminate()
        assert running.process.wait(5) == 0
        assert waiting.result(5) == "service"


def test_another_process_of_its_user_cannot_look_into_the_service(service: Any) -> None:
    """Both need the same right as reading its memory, whatever the machine allows besides."""
    for name in ("environ", "maps"):
        with pytest.raises(PermissionError):
            Path(f"/proc/{service.http}/{name}").read_bytes()


# --- the first process, which may switch the user ------------------------------------------------


def request(message: bytes, connections: int) -> Any:
    """What the starter makes of a message that comes with so many connections."""
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    with ours, theirs, open(os.devnull) as nothing:
        socket.send_fds(theirs, [message], [nothing.fileno()] * connections)
        found = starter.read_request(ours)
    if found:
        os.close(found[2])
        return found[:2]
    return None


@pytest.mark.parametrize("what", ["call", "make", "remove", "clean", "end"])
def test_the_starter_takes_five_kinds_of_requests(what: str) -> None:
    for number in (1, MOST_REPOSITORIES):
        assert request(f"{what} {number}".encode(), 1) == (what, number)
    assert (id_of(1), id_of(MOST_REPOSITORIES)) == (20001, 65533)


@pytest.mark.parametrize(
    "message",
    [
        b"call 0", b"call -1", b"call 45534", b"call 99999", b"call 100000", b"call 4294967297",
        b"call", b"call ", b"call 1 2", b"call 1\n", b"CALL 1", b"stop 1", b"call 1; end 2",
        b"call \xd9\xa1", b"call 1" + b" " * 100, b"x" * 70_000,
    ],
)  # fmt: skip
def test_the_starter_ends_at_any_other_request(message: bytes) -> None:
    with pytest.raises(starter.Broken):
        request(message, 1)


@pytest.mark.parametrize("connections", [0, 2, 9])
def test_the_starter_ends_at_a_request_without_its_one_connection(connections: int) -> None:
    with pytest.raises(starter.Broken):
        request(b"call 1", connections)


def test_the_starter_ends_with_the_service() -> None:
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    theirs.close()
    with ours:
        assert starter.read_request(ours) is None


@pytest.mark.parametrize("name", [b"\xff\xfe", b"\rUid:\t20002\t", b"x\nUid:\t20002\t"])
def test_the_name_of_a_process_says_nothing_about_its_user(name: bytes) -> None:
    """Whoever runs a program chooses its name, in any bytes."""
    rename = (
        "import ctypes, sys; ctypes.CDLL(None).prctl(15, bytes.fromhex(sys.argv[1]), 0, 0, 0);"
        "print(flush=True); sys.stdin.read()"
    )
    with subprocess.Popen(
        [sys.executable, "-c", rename, name.hex()], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    ) as process:
        assert process.stdin and process.stdout and process.stdout.readline()
        assert starter._runs(os.getuid()) and not starter._runs(id_of(2))
        process.stdin.close()


def test_an_id_that_cannot_be_ended_ends_the_container(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never "done" while something of the id still runs: the next call would share it."""
    monkeypatch.setattr(starter, "SECONDS_TO_END", 0)
    monkeypatch.setattr(starter, "_runs", lambda user: True)
    monkeypatch.setattr(os, "seteuid", lambda user: None)
    monkeypatch.setattr(os, "kill", lambda pid, signal: None)
    with pytest.raises(starter.Broken):
        starter.end(id_of(1))


def test_cleaning_takes_as_long_for_many_closed_folders_as_for_one(tmp_path: Path) -> None:
    """One program for all of them, not one for each; a link leads it nowhere else."""
    shared, kept, tools = tmp_path / "shared", tmp_path / "kept", tmp_path / "tools"
    for folder in (shared, kept, tools):
        folder.mkdir()
    (kept / "file").write_text("kept")
    kept.chmod(0o500)
    (shared / "link").symlink_to(kept)
    for number in range(300):
        deep = shared / f"{number}" / "deep"
        deep.mkdir(parents=True)
        (deep / "file").write_text("left")
        deep.chmod(0)
        deep.parent.chmod(0)
    counting = tools / "chmod"
    counting.write_text(f'#!/bin/sh\necho >>{tools}/count\nexec /usr/bin/chmod "$@"\n')
    counting.chmod(0o755)
    script = re.sub(r'where=".*"', f'where="{shared}"', starter.CLEAN).replace("ipcrm --all", "")
    ours, theirs = socket.socketpair()
    with ours, theirs:
        path = {"PATH": f"{tools}:/usr/bin:/bin"}
        subprocess.run(
            ["sh", "-c", script, "sh", str(os.getuid())], stdin=theirs.fileno(), env=path
        )
        theirs.shutdown(socket.SHUT_WR)
        assert ours.recv(100) == b"clean\n"
    assert list(shared.iterdir()) == []
    assert (kept / "file").read_text() == "kept" and kept.stat().st_mode & 0o777 == 0o500
    assert (tools / "count").read_text().count("\n") == 1


@pytest.mark.parametrize("found", [b"", TimeoutError()])
def test_what_cannot_be_cleaned_ends_the_container(
    monkeypatch: pytest.MonkeyPatch, found: Any
) -> None:
    """Never silently: what stays would fill the folders that all repositories share."""

    def ask(self: Any, what: str, *_: object) -> bytes:
        if what == "clean" and isinstance(found, Exception):
            raise found
        return b"" if what == "clean" else b"+{}"

    class Ended(Exception):
        pass

    def leave(code: int) -> None:
        raise Ended

    monkeypatch.setattr(service_module, "SPARE_SECONDS", 0.2)
    monkeypatch.setattr(service_module.Starter, "_ask", ask)
    monkeypatch.setattr(os, "_exit", leave)
    ours, theirs = socket.socketpair()
    call = Call(1, 5, read_address("https://git.test/a.git"), HERE)
    with ours, theirs, pytest.raises(Ended):
        service_module.Starter(ours).call("/branches", call, b"")


def test_only_the_first_process_of_the_git_service_may_switch_the_user() -> None:
    """Which process of the container has the two rights: scripts/acceptance/git_service.sh."""
    services = yaml.safe_load((PLATFORM.parent / "deploy/dev/compose.yaml").read_text())["services"]
    added = {name: one["cap_add"] for name, one in services.items() if one.get("cap_add")}
    assert added == {"git": ["SETUID", "SETGID"], "git-copies": ["CHOWN"]}
    git = services["git"]
    assert (git["user"], git["cap_drop"], git["read_only"]) == ("0:0", ["ALL"], True)
    assert git["security_opt"] == ["no-new-privileges:true"] and "privileged" not in git
    assert git["command"][:3] == ["python", "-m", "source.git_service.starter"]
    images = [PLATFORM.parent / ".devcontainer/Dockerfile"]
    images.append(PLATFORM.parent / "scripts/acceptance/git_service/Dockerfile")
    for image in images:  # ssh works only for a user with a name
        assert f"seq {id_of(1)} {id_of(MOST_REPOSITORIES)} |" in image.read_text()
        # Python's own library is compiled once, and not again by each call: no call may write it.
        assert "\nRUN python -m compileall -q /usr/local/lib/python3.12\n" in image.read_text()


def test_a_connection_from_the_container_itself_is_closed_unread() -> None:
    assert service_module.is_own(HERE) and service_module.is_own("127.9.9.9")
    assert not service_module.is_own("192.0.2.1")
    with service_module.Server((HERE, 0), service_module.Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        with socket.create_connection((HERE, server.server_port), 10) as inside:
            inside.sendall(b"POST /fetch HTTP/1.1\r\nContent-Length: 0\r\n\r\n")
            with contextlib.suppress(ConnectionResetError):
                assert inside.recv(100) == b""
        server.shutdown()


def test_only_another_container_of_its_network_is_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The host's own connections come from the network's gateway, and the service asks nobody who
    he is. A made-up table of the kernel, as a little-endian machine writes it."""
    table = tmp_path / "route"
    table.write_text(
        "Iface Destination Gateway Flags RefCnt Use Metric Mask MTU Window IRTT\n"
        "eth0 00000000 010012AC 0003 0 0 0 00000000 0 0 0\n"  # default: by 172.18.0.1
        "eth0 000012AC 00000000 0001 0 0 0 0000FFFF 0 0 0\n"  # 172.18.0.0/16
    )
    monkeypatch.setattr(service_module, "ROUTES", table)
    assert service_module.is_neighbour("172.18.0.3")
    for outside in ("172.18.0.1", "172.17.0.2", "192.0.2.1", "10.0.0.1"):
        assert not service_module.is_neighbour(outside), outside
    monkeypatch.setattr(service_module, "is_own", lambda address: False)
    with service_module.Server((HERE, 0), service_module.Handler) as server:
        assert server.verify_request(None, ("172.18.0.3", 1))
        assert not server.verify_request(None, ("172.18.0.1", 1))
    monkeypatch.setattr(service_module, "ROUTES", tmp_path / "gone")
    assert not service_module.is_neighbour("172.18.0.3")  # unknown is refused


@pytest.mark.parametrize("code", [errno.EADDRINUSE, errno.EMFILE, errno.ENOBUFS, errno.EACCES])
@pytest.mark.parametrize("where", ["bind", "socket"])
def test_an_address_counts_as_foreign_only_when_the_kernel_says_so(
    monkeypatch: pytest.MonkeyPatch, code: int, where: str
) -> None:
    """A program inside can take every free port of an own address, or every socket there is."""

    def refuse(*_: object) -> None:
        raise OSError(code, "no")

    owner = socket.socket if where == "bind" else socket
    monkeypatch.setattr(owner, where, refuse)
    assert service_module.is_own(HERE)


# --- the key goes to one process only ----------------------------------------------------------


@pytest.fixture
def folder(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """For an agent started in this process, whose other children are not to be ended with it. A
    socket's path has room for some 100 characters, which pytest's own folders can pass."""
    monkeypatch.setattr(processes, "_strays", lambda: [])
    with tempfile.TemporaryDirectory(dir="/tmp") as name:
        yield Path(name)


@pytest.fixture
def key(folder: Path) -> SimpleNamespace:
    make = ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "", "-f", str(folder / "key")]
    subprocess.run(make, check=True)
    public = (folder / "key.pub").read_text().split()[1]
    return SimpleNamespace(fields=read_key((folder / "key").read_text()), public=public)


def test_the_agent_of_the_call_holds_its_key(folder: Path, key: Any) -> None:
    with git_module._agent(folder, key.fields, time.monotonic() + 10) as path:
        env = {"SSH_AUTH_SOCK": str(path)}
        listed = subprocess.run(["ssh-add", "-L"], env=env, check=True, capture_output=True)
    assert listed.stdout.decode().split()[:2] == ["ssh-ed25519", key.public]


@pytest.mark.parametrize("when", ["before the agent", "after the agent"])
def test_a_listener_that_is_not_the_agent_gets_nothing(
    folder: Path, key: Any, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    path = folder / "agent"
    received: list[bytes] = []

    def listen() -> None:
        with server, server.accept()[0] as caller:
            caller.settimeout(5)
            received.append(caller.recv(65536))

    with socket.socket(socket.AF_UNIX) as server:
        server.settimeout(5)
        listener = threading.Thread(target=listen, daemon=True)

        def start(*args: Any) -> subprocess.Popen[bytes]:
            if when == "after the agent":
                process = processes.start(*args)
                wait_until(path.exists)
                path.unlink()
            server.bind(str(path))
            server.listen()
            listener.start()
            return process if when == "after the agent" else processes.start(*args)

        monkeypatch.setattr(git_module, "start", start)
        with (
            pytest.raises(Refused) as error,
            git_module._agent(folder, key.fields, time.monotonic() + 10),
        ):
            pass
        listener.join()
    assert received == [b""]
    assert error.value.reason == "failed"


def test_an_agent_that_does_not_start_ends_the_call_at_once(folder: Path, key: Any) -> None:
    deep = folder / ("x" * 120)  # too long for a socket
    deep.mkdir()
    began = time.monotonic()
    with (
        pytest.raises(Refused) as error,
        git_module._agent(deep, key.fields, began + 10),
    ):
        pass
    assert error.value.reason == "failed" and time.monotonic() - began < 5


# --- the caller's side ------------------------------------------------------------------------


@pytest.fixture
def liar() -> Iterator[SimpleNamespace]:
    """A service that answers whatever a test tells it to."""
    said = SimpleNamespace(status=200, body=b"", slow=False)

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(said.status)
            self.end_headers()
            with contextlib.suppress(OSError):
                while said.slow:
                    self.wfile.write(b" ")
                    time.sleep(0.05)
                self.wfile.write(said.body)

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = http.server.ThreadingHTTPServer((HERE, 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    said.url = f"http://{HERE}:{server.server_address[1]}"
    yield said
    server.shutdown()


GOOD = {"branches": {"main": COMMIT}, "tags": {}, "size": 5}


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (200, b""),
        (200, b"<html>"),
        (200, b"[]"),
        (200, b"[" * 100_000),
        (200, json.dumps(GOOD | {"note": "x"})),
        (200, json.dumps({"branches": {"main": COMMIT}})),
        (200, json.dumps(GOOD | {"branches": {"main": "x" * 40}})),
        (200, json.dumps(GOOD | {"branches": {"main": COMMIT + "\n"}})),
        (200, json.dumps(GOOD | {"branches": {"main": None}})),
        (200, json.dumps(GOOD | {"branches": {"other": COMMIT}})),
        (200, json.dumps(GOOD | {"branches": {}})),
        (200, json.dumps(GOOD | {"branches": ["main"]})),
        (200, json.dumps(GOOD | {"size": -1})),
        (200, json.dumps(GOOD | {"size": "5"})),
        (200, json.dumps(GOOD | {"size": True})),
        (200, json.dumps(GOOD) + " " * (9 * MB)),
        (200, json.dumps({"error": "size"})),
        (400, json.dumps({"error": "<b>made up</b>"})),
        (400, json.dumps({"error": ["size"]})),
        (400, json.dumps({"error": "size", "more": 1})),
        (500, json.dumps(GOOD)),
        (302, b""),
    ],
)
def test_the_client_passes_on_no_answer_it_does_not_know(liar: Any, status: int, body: Any):
    liar.status, liar.body = status, body if isinstance(body, bytes) else body.encode()
    remote = Remote("https://git.test/a.git", HERE)
    assert reason(lambda: fetch(liar.url, 1, remote, ["main"], 5, MB)) == "service"


GOOD_COMMIT = [COMMIT, "Title", "Author", 1700000000]


@pytest.mark.parametrize(
    "answer",
    [
        {}, {"main": []}, {"other": {"commits": [], "gone": []}},
        *({"main": {"commits": one, "gone": []}} for one in (
            None, [GOOD_COMMIT] * 2, [[*GOOD_COMMIT, 1]], [["x" * 40, *GOOD_COMMIT[1:]]],
            [[COMMIT, "a\nb", "A", 1]], [[COMMIT, "x" * 201, "A", 1]], [[COMMIT, "T", None, 1]],
            [[COMMIT, "T", "a\u202eb", 1]], [[COMMIT, "T", "A", -1]], [[COMMIT, "T", "A", 1.5]],
            [[COMMIT, "T", "A", 253402300800]], [[COMMIT, "T", "A", True]],
            [GOOD_COMMIT, ["2" * 40, *GOOD_COMMIT[1:]], ["3" * 40, *GOOD_COMMIT[1:]]],
        )),
        {"main": {"commits": [], "gone": ["2" * 40]}},  # nobody asked about it
        {"main": {"commits": [], "gone": None}},
        {"main": {"commits": [], "gone": [], "more": 1}},
    ],
)  # fmt: skip
def test_the_client_passes_on_no_commit_it_did_not_expect(liar: Any, answer: Any) -> None:
    def ask() -> dict[str, OnBranch]:
        return commits(liar.url, 1, MARK, {"main": [COMMIT]}, 2, 5)

    liar.body = json.dumps({"branches": answer}).encode()
    assert reason(ask) == "service"
    liar.body = json.dumps({"branches": {"main": {"commits": [GOOD_COMMIT], "gone": [COMMIT]}}})
    liar.body = liar.body.encode()
    assert ask()["main"].newest == [Commit(COMMIT, "Title", "Author", 1700000000)]


def test_the_client_checks_the_names_of_a_branch_list(liar: Any) -> None:
    liar.body = json.dumps({"branches": {"../x": COMMIT}, "tags": {}, "left_out": 0}).encode()
    remote = Remote("https://git.test/a.git", HERE)
    assert reason(lambda: branches(liar.url, 1, remote, 5)) == "service"


@pytest.mark.parametrize("size", [2**63, -1, 1.5, True, "1"])
def test_the_client_takes_only_a_size_the_database_can_hold(liar: Any, size: Any) -> None:
    liar.body = json.dumps(GOOD | {"size": size}).encode()
    remote = Remote("https://git.test/a.git", HERE)
    assert reason(lambda: fetch(liar.url, 1, remote, ["main"], 5, MB)) == "service"


@pytest.mark.parametrize(
    "body",
    [
        b"{}", b'{"can_write": null}', b'{"can_write": 0}', b'{"can_write": "no"}',
        b'{"can_write": false, "more": 1}', b'{"host_key": "ssh-ed25519 x"}', b'{"host_key": 1}',
    ],
)  # fmt: skip
def test_no_half_answer_says_who_the_host_is_or_that_a_key_only_reads(liar: Any, body: Any) -> None:
    liar.body = body
    remote = Remote("git@git.test:a.git", HERE, HOST_KEY, "key")
    assert reason(lambda: can_write(liar.url, 1, remote, 5)) == "service"
    assert reason(lambda: host_key(liar.url, 1, remote.address, HERE, 5)) == "service"


@pytest.mark.parametrize("length", [41, 42, 43])
def test_a_host_key_that_cannot_be_read_is_no_answer(liar: Any, length: int) -> None:
    """Base64 has four letters for three bytes, so there is no text of these lengths."""
    liar.body = json.dumps({"host_key": "ssh-ed25519 " + "A" * length}).encode()
    assert reason(lambda: host_key(liar.url, 1, "git@git.test:a.git", HERE, 5)) == "service"
    liar.body = json.dumps({"host_key": HOST_KEY}).encode()
    assert host_key(liar.url, 1, "git@git.test:a.git", HERE, 5) == HOST_KEY


@pytest.mark.parametrize("service", ["", "https://git.internal:8443", "git:8080"])
def test_without_an_http_address_of_the_service_nothing_is_sent(
    monkeypatch: pytest.MonkeyPatch, service: str
) -> None:
    asked: list[Any] = []
    monkeypatch.setattr("source.git_client._post", lambda *args: asked.append(args))
    remote = Remote("git@git.test:a.git", HERE, HOST_KEY, "key")
    for call in (branches, can_write):
        with pytest.raises(GitServiceError) as error:
            call(service, 1, remote, 5)
        assert error.value.reason == "service"
    assert asked == []


@pytest.mark.parametrize("url", ["https://shiso.example.com", "http://localhost:8000"])
def test_shiso_starts_without_the_service_and_makes_up_no_address(
    run_python: Any, url: str
) -> None:
    code = "from django.conf import settings; print(repr(settings.SHISO_GIT_SERVICE))"
    started = run_python(code, SHISO_BASE_URL=url, SHISO_TRUSTED_PROXY_COUNT="1")
    assert (started.returncode, started.stdout.strip()) == (0, "''"), started.stderr


def refused_push(folder: Path, monkeypatch: pytest.MonkeyPatch, words: str) -> Callable[[], Any]:
    """The question whether a key can write, put to a host that ends the push with these words."""
    ssh = folder / "host"
    ssh.write_text(f"#!/bin/sh\ncat >&2 <<'END'\n{words}\nEND\nexit 1\n")
    ssh.chmod(0o700)
    call = Call(1, 20, read_address("git@git.test:a.git"), HERE, HOST_KEY)

    @contextlib.contextmanager
    def git_for(call: Call, deadline: float, authority: str | None) -> Iterator[git_module.Git]:
        git = git_module.Git(call, folder, deadline, authority)
        git.env |= {"GIT_SSH_COMMAND": str(ssh), "GIT_SSH_VARIANT": "ssh"}
        yield git

    monkeypatch.setattr(calls, "git_for", git_for)
    # A call ends every program below its own process: here also the service of these tests.
    monkeypatch.setattr(processes, "_strays", list)
    return lambda: calls.can_write(call, folder, None)


@pytest.mark.parametrize(
    "words",
    [
        "ERROR: The key you are authenticating with has been marked as read only.",
        "remote:\nremote: ERROR: This deploy key does not have write access to this project.",
        "conq: repository access denied. access via a deployment key is read-only.",
        "Deploy Key: 7:shiso is not authorized to write to acme/x.",
        "ERROR: This deploy key is read-only.",
    ],
)
def test_a_host_that_says_the_key_only_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, words: str
) -> None:
    assert refused_push(tmp_path, monkeypatch, words)() == {"can_write": False}


@pytest.mark.parametrize(
    "words",
    [
        "error: unable to create temporary file: Read-only file system",
        "fatal: cannot open /srv/git/deploy key: Read-only file system",
        "ERROR: This repository was archived so it is read-only.",
        "Mirror Repository acme/deploy-key is read-only",
        "The key you used is good, but the repository is read-only.",
        "This deploy key is known.\nThe disk is read-only.",
        "You are not authorized to write to this project.",
    ],
)
def test_other_words_about_reading_say_nothing_about_the_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, words: str
) -> None:
    with pytest.raises(Refused) as refused:
        refused_push(tmp_path, monkeypatch, words)()
    assert refused.value.reason != "read_only"


@pytest.mark.parametrize("path", ["/host-key", "/can-write"])
def test_only_ssh_has_a_host_key_and_a_key_that_could_write(service: Any, path: str) -> None:
    body = {"repository": 1, "address": "https://git.test/a.git", "ip": HERE, "seconds": 5}
    if path == "/can-write":
        body |= {"host_key": None, "key": None}
    assert post(service, path, json.dumps(body).encode()) == (400, {"error": "address"})


def test_the_client_takes_a_good_answer_and_a_known_reason(liar: Any) -> None:
    remote = Remote("https://git.test/a.git", HERE)
    liar.body = json.dumps(GOOD).encode()
    assert fetch(liar.url, 1, remote, ["main"], 5, MB).commits == {"main": COMMIT}
    liar.status, liar.body = 502, b'{"error": "key_refused"}'
    with pytest.raises(GitServiceError) as error:
        fetch(liar.url, 1, remote, ["main"], 5, MB)
    assert error.value.reason == "key_refused" and "refuses the key" in str(error.value)


def test_the_client_gives_up_on_a_service_that_never_ends(
    liar: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("source.git_client.GRACE_SECONDS", 1)
    liar.slow = True
    began = time.monotonic()
    remote = Remote("https://git.test/a.git", HERE)
    assert reason(lambda: branches(liar.url, 1, remote, 1)) == "service"
    assert time.monotonic() - began < 4


def test_a_key_shows_in_no_text_of_the_caller() -> None:
    assert "a-secret-key" not in repr(Remote("git@git.test:a.git", HERE, HOST_KEY, "a-secret-key"))


# --- the shape of the code --------------------------------------------------------------------


def test_the_service_imports_the_standard_library_and_itself_only() -> None:
    files = sorted(SERVICE.glob("*.py"))
    assert files
    for path in files:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                assert node.level == 0
                names = [node.module or ""]
            else:
                continue
            for name in names:
                assert name.split(".")[0] in sys.stdlib_module_names or (
                    name == "source.git_service" or name.startswith("source.git_service.")
                ), f"{path.name} imports {name}"


def test_no_other_platform_file_starts_git() -> None:
    """A program list that starts with git, or a command line that does."""
    found = []
    for path in PLATFORM.rglob("*.py"):
        parts = path.relative_to(PLATFORM).parts
        if {"tests", "node_modules"} & set(parts) or path.is_relative_to(SERVICE):
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.List | ast.Tuple):
                first = next(iter(node.elts), None)
            elif isinstance(node, ast.Call):
                first = next(iter(node.args), None)
            else:
                continue
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                words = first.value.split()
                if words and words[0].rpartition("/")[2] == "git":
                    found.append(f"{path.relative_to(PLATFORM)}:{node.lineno}")
    assert found == []
