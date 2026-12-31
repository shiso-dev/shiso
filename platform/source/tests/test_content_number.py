"""The content number of a commit, as the Git service calculates it from SHISO's copies. It gets
signed later, so every byte of a repository is hostile here."""

import hashlib
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from source import git_client
from source.compare import NUMBER_SECONDS
from source.git_client import GitServiceError, Remote
from source.git_service import number
from source.git_service.content_number import content_number
from source.git_service.rules import Refused
from source.tests import git_host
from source.tests.git_host import add_commit, git, make_repository
from source.tests.test_git_service import (  # noqa: F401
    HERE,
    MARK,
    MB,
    NUMBERS,
    OTHER_MARK,
    host,
    post,
    service,
)

PROJECT, OTHER_PROJECT = 7, 8
ONE, TWO = "1" * 40, "2" * 40


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Repo:
    """A repository at the test host, and SHISO's copy of it."""

    def __init__(self, host: Any, service: Any, tmp: str, project: int = PROJECT) -> None:  # noqa: F811
        self.number, self.mark, self.project = next(NUMBERS), MARK, project
        self.folder = make_repository(host.folder / "repositories" / f"{tmp}-{self.number}.git")
        self.work = self.folder.with_suffix(".work")
        self.url, self.service = host.url(self.folder.name), service

    def fetch(self) -> None:
        remote = Remote(self.url, HERE, project=self.project)
        # The limit of the product, so that a slow PC does not decide what these tests say.
        git_client.fetch(
            self.service.url, self.number, self.mark, remote, ["main"], [], NUMBER_SECONDS, 50 * MB
        )

    def commit(self, *cached: str) -> str:
        """Commit what is in the index, with `mode,object,path` entries added, and fetch it."""
        for entry in cached:
            git("update-index", "--add", "--cacheinfo", entry, folder=self.work)
        git("commit", "-q", "--allow-empty", "-m", "c", folder=self.work)
        git("push", "-q", "-f", "origin", "HEAD:refs/heads/main", folder=self.work)
        self.fetch()
        return git("rev-parse", "HEAD", folder=self.work)

    def blob(self, data: bytes) -> str:
        (self.work / "blob").write_bytes(data)
        found = git("hash-object", "-w", "blob", folder=self.work)
        (self.work / "blob").unlink()
        return found

    def number_of(
        self, commit: str, *parts: tuple[str, "Repo"], seconds: int = NUMBER_SECONDS
    ) -> str:
        wanted = [(folder, one.number, one.mark) for folder, one in parts]
        return git_client.number(
            self.service.url, self.number, self.mark, self.project, commit, wanted, seconds
        )


@pytest.fixture
def repo(host: Any, service: Any, request: pytest.FixtureRequest) -> Any:  # noqa: F811
    name = "".join(c for c in request.node.name if c.isalnum())[:40]
    return lambda **how: Repo(host, service, name, **how)


def refused(work: Any) -> str:
    with pytest.raises(GitServiceError) as error:
        work()
    return error.value.reason


README = (b"README.txt", "file", digest(b"one\n"))


def with_sub(repo: Any, **how: Any) -> tuple[Repo, Repo, str, str]:
    """A main repository with a submodule at `oca/web`."""
    sub, main = repo(**how), repo()
    inside = sub.commit()
    return main, sub, main.commit(f"160000,{inside},oca/web"), inside


# --- the map of submodules -------------------------------------------------------------------


def test_the_number_covers_the_files_of_the_submodules(repo: Any) -> None:
    main, sub, commit, _ = with_sub(repo)
    assert main.number_of(commit, ("oca/web", sub)) == content_number(
        [README, (b"oca/web/README.txt", "file", digest(b"one\n"))]
    )


def test_a_repository_of_another_project_is_refused_and_its_copy_stays(repo: Any) -> None:
    main, sub, commit, _ = with_sub(repo, project=OTHER_PROJECT)
    copy = sub.service.store / f"{sub.number}.git"
    before = sorted(copy.rglob("*"))
    assert refused(lambda: main.number_of(commit, ("oca/web", sub))) == "other_project"
    assert sorted(copy.rglob("*")) == before


def test_a_wrong_mark_is_refused_and_removes_nothing(repo: Any) -> None:
    main, sub, commit, _ = with_sub(repo)
    copy = sub.service.store / f"{sub.number}.git"
    before = sorted(copy.rglob("*"))
    sub.mark = OTHER_MARK
    assert refused(lambda: main.number_of(commit, ("oca/web", sub))) == "no_copy"
    assert sorted(copy.rglob("*")) == before


def test_the_map_has_exactly_the_submodules_of_the_tree(repo: Any) -> None:
    main, sub, commit, _ = with_sub(repo)
    for parts in ((), (("oca/other", sub),), (("oca/web", sub), ("oca/other", sub))):
        assert refused(lambda parts=parts: main.number_of(commit, *parts)) == "submodules"


def test_a_submodule_commit_on_no_branch_is_refused(repo: Any) -> None:
    sub, main = repo(), repo()
    lost = sub.commit()
    git("commit", "-q", "--amend", "--allow-empty", "-m", "new", folder=sub.work)
    sub.commit()
    commit = main.commit(f"160000,{lost},oca/web")
    assert refused(lambda: main.number_of(commit, ("oca/web", sub))) == "loose"


def test_one_repository_at_two_folders(repo: Any) -> None:
    sub, main = repo(), repo()
    inside = sub.commit()
    commit = main.commit(f"160000,{inside},a", f"160000,{inside},b")
    assert main.number_of(commit, ("a", sub), ("b", sub)) == content_number(
        [README, (b"a/README.txt", "file", digest(b"one\n")),
         (b"b/README.txt", "file", digest(b"one\n"))]
    )  # fmt: skip


def test_the_inner_call_is_not_reachable(service: Any) -> None:  # noqa: F811
    status, _ = post(service, "/list", b"{}")
    assert status == 404


# --- two contents, never one number ----------------------------------------------------------


def test_file_program_and_link_with_the_same_bytes_differ(repo: Any) -> None:
    main = repo()
    target = main.blob(b"README.txt")
    found = {
        main.number_of(main.commit(f"{mode},{target},x")) for mode in ("100644", "100755", "120000")
    }
    assert len(found) == 3
    assert content_number([README, (b"x", "link", digest(b"README.txt"))]) in found


def test_names_that_are_not_utf8_and_names_with_line_breaks(repo: Any) -> None:
    main = repo()
    (main.work / "caf\udce9\n x").write_bytes(b"two")
    git("add", "-A", folder=main.work)
    assert main.number_of(main.commit()) == content_number(
        [README, (b"caf\xe9\n x", "file", digest(b"two"))]
    )


def test_a_large_file_is_hashed_whole(repo: Any) -> None:
    main = repo()
    data = bytes(range(256)) * 40_000  # past every limit of one answer of the service
    (main.work / "big").write_bytes(data)
    git("add", "-A", folder=main.work)
    assert main.number_of(main.commit()) == content_number([README, (b"big", "file", digest(data))])


@pytest.mark.parametrize("target", [b"a\0b", b"", b"x" * 5000], ids=["nul", "empty", "long"])
def test_a_link_that_no_disk_can_hold_has_no_number(repo: Any, target: bytes) -> None:
    main = repo()
    commit = main.commit(f"120000,{main.blob(target)},x")
    assert refused(lambda: main.number_of(commit)) == "odd_entry"


def line(mode: str, path: bytes, kind: str = "blob", sha: str = ONE) -> bytes:
    return f"{mode} {kind} {sha}       1\t".encode() + path + b"\0"


@pytest.mark.parametrize(
    "listing",
    [
        line("100664", b"a"),
        line("100644", b".git/config"),
        line("100644", b"a/../b"),
        line("100644", b"a") + line("100755", b"a"),
        line("120000", b"a") + line("100644", b"a/b"),
        line("100644", b"a") + line("100644", b"a.b") + line("100644", b"a/b"),
        line("160000", b"a", "commit") + line("100644", b"a/b"),
    ],
    ids=["mode", "dotgit", "dots", "twice", "below_link", "below_file", "below_submodule"],
)  # fmt: skip
def test_a_tree_that_no_folder_can_be_is_refused(listing: bytes) -> None:
    with pytest.raises(Refused) as error:
        number.records(listing)
    assert error.value.reason == "odd_entry"


def test_two_names_that_are_one_path_in_two_parts_are_refused() -> None:
    with pytest.raises(Refused):
        number.joined([(b"a/x", "file", ONE)], [(b"a", [(b"x", "file", TWO)])])


# --- while something else happens to the copy ------------------------------------------------


def test_a_number_asked_while_fetches_run_is_the_same(
    repo: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The host answers the fetch only once the number is asked, so the number is asked while the
    fetch is under way, and takes its turn with it for the copy."""
    main, sub, commit, _ = with_sub(repo)
    expected = main.number_of(commit, ("oca/web", sub))
    add_commit(sub.folder, "more", b"more\n")  # new objects for the fetch to bring
    reached, go_on = threading.Event(), threading.Event()
    answer = git_host.Handler._backend

    def held(self: Any, *args: Any) -> None:
        reached.set()
        go_on.wait()
        answer(self, *args)

    monkeypatch.setattr(git_host.Handler, "_backend", held)
    with ThreadPoolExecutor(2) as pool:
        try:
            fetch = pool.submit(sub.fetch)
            assert reached.wait(NUMBER_SECONDS)
            number_now = pool.submit(main.number_of, commit, ("oca/web", sub))
            time.sleep(1)  # for the question to arrive; it cannot end before the fetch has
            assert not number_now.done()
        finally:
            go_on.set()
        fetch.result()
        assert number_now.result() == expected
    assert main.number_of(commit, ("oca/web", sub)) == expected


def test_a_number_after_the_packs_were_joined_is_the_same(repo: Any) -> None:
    main = repo()
    commit = main.commit()
    expected = main.number_of(commit)
    git("repack", "-a", "-d", "-k", "-q", folder=main.service.store / f"{main.number}.git")
    assert main.number_of(commit) == expected


def test_a_commit_that_is_not_there_has_no_number(repo: Any) -> None:
    main = repo()
    main.commit()
    assert refused(lambda: main.number_of(TWO)) == "commit_gone"
