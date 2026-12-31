"""A commit is "Ready" only when its number can be made and a server would take it."""

import importlib
import json
import subprocess
from typing import Any

import pytest
from django.apps import apps

from base.tests.authority_helpers import world  # noqa: F401
from base.tests.m02_world import ensure_roles
from source import checking, git_client
from source.git_service import number
from source.git_service.rules import LARGEST_LIST
from source.models import Commit, CommitProblem
from source.tests.checking_helpers import git, working  # noqa: F401
from source.tests.checking_helpers import number as commit_number
from source.tests.repository_helpers import names  # noqa: F401
from source.tests.test_content_number import repo  # noqa: F401
from source.tests.test_git_service import MARK, MB, host, service  # noqa: F401
from source.tests.test_reading_commits import (  # noqa: F401
    commit_of,
    contents,
    followed,
    holds,
    module,
    with_sub,
)

# Of one repository: files, room, list, links, bytes of links, bytes of its answer.
AT = [
    number.MOST_FILES, number.LARGEST_CODE, number.MOST_LISTED, number.MOST_LINKS_OF_A_VERSION,
    number.MOST_LINK_BYTES, LARGEST_LIST,
]  # fmt: skip
OVER = [
    (0, "It holds 150,001 files, more than the 150,000 that SHISO can deploy."),
    (1, "Its files take 5,121 MB on a disk, more than the 5,120 MB that a server takes."),
    (2, "The names of its files take 65 MB, more than the 64 MB that SHISO can deploy."),
    (3, "It holds 10,001 links, more than the 10,000 that a server takes."),
    (4, "The paths and targets of its links take 9 MB, more than the 8 MB that a server takes."),
    (5, "The names of its files take 25 MB, more than the 24 MB that SHISO can deploy."),
]


def used(at: int, value: int) -> tuple[int, ...]:
    return tuple(value if index == at else 1 for index in range(len(AT)))


def read(world: Any, holds: Any, **answers: Any) -> tuple[str, list[str]]:  # noqa: F811
    ensure_roles()
    holds.update({commit_number(title): answer for title, answer in answers.items()})
    repository, _ = followed(world.a1)
    checking.look(repository.pk)
    commit = commit_of(repository)
    stops = CommitProblem.objects.filter(commit=commit, stops=True)
    return commit.state, [one.text for one in stops]


@pytest.mark.django_db
@pytest.mark.parametrize("at", range(len(AT)))
def test_a_commit_at_a_limit_is_ready(world: Any, holds: Any, at: int) -> None:  # noqa: F811
    assert read(world, holds, one=contents(used=used(at, AT[at]))) == ("ready", [])


@pytest.mark.django_db
@pytest.mark.parametrize("at,text", OVER)
def test_one_over_a_limit_is_no_ready_commit(world: Any, holds: Any, at: int, text: str) -> None:  # noqa: F811
    found = contents(modules=[module("shop")], used=used(at, AT[at] + 1))
    assert read(world, holds, one=found) == ("problems", [text])
    assert Commit.objects.get(state="problems").modules.count() == 1  # still shown


@pytest.mark.django_db
def test_the_limits_count_over_the_whole_commit(world: Any, holds: Any) -> None:  # noqa: F811
    working(world.a1, address="https://git.example.com/oca/web.git", use="submodule")
    half = used(0, number.MOST_FILES // 2 + 1)
    state, texts = read(world, holds, one=with_sub(used=half), sub=contents(used=half))
    assert (state, texts) == ("problems", [OVER[0][1].replace("150,001", "150,002")])


@pytest.mark.django_db
def test_a_commit_without_any_file_is_not_ready(world: Any, holds: Any) -> None:  # noqa: F811
    state, texts = read(world, holds, one=contents(used=(0, 0, 0, 0, 0, 0)))
    assert (state, texts) == ("problems", ["It holds no file."])


@pytest.mark.django_db
def test_commits_read_before_the_count_are_read_again(world: Any, holds: Any) -> None:  # noqa: F811
    assert read(world, holds)[0] == "ready"
    migration = importlib.import_module("source.migrations.0009_content_number")
    migration.read_again(apps, None)
    assert list(Commit.objects.values_list("state", flat=True)) == ["unread"]


def test_reading_and_number_count_a_commit_the_same(repo: Any) -> None:  # noqa: F811
    one = repo()
    (one.work / "a").mkdir()
    (one.work / "a" / "b").write_bytes(b"x" * 5000)
    git_command = importlib.import_module("source.tests.git_host").git
    git_command("add", "a/b", folder=one.work)
    link = one.blob(b"a/b")
    commit = one.commit(f"120000,{link},l")
    found = git_client.read(one.service.url, one.number, one.mark, commit, MB, 30)
    files, room, listed, links, link_bytes, answer = found.used
    # README.txt (4 bytes), a/b (5,000 bytes, its folder) and the link "l" (3 bytes of target)
    assert (files, room, links, link_bytes) == (3, 5 * number.BLOCK, 1, 4)
    assert listed == sum(map(len, ("README.txt", "a/b", "l"))) + 3 * number.ENTRY_BYTES
    assert number.ANSWER_FRAME + 200 < answer < number.ANSWER_FRAME + 400


@pytest.mark.parametrize(
    "kind,entry",
    [
        ("long_link", "120000,{long},l"),
        ("deep_path", "100644,{file}," + "d/" * number.MOST_PARTS + "f"),
    ],
)
def test_what_no_number_takes_is_a_problem_of_the_reading(repo: Any, kind: str, entry: str) -> None:  # noqa: F811
    one = repo()
    commit = one.commit(entry.format(long=one.blob(b"./" * 2048), file=one.blob(b"x")))
    found = git_client.read(one.service.url, one.number, one.mark, commit, MB, 30)
    assert kind in [problem.kind for problem in found.problems]
    assert one_refuses(one, commit) == "odd_entry"


def one_refuses(one: Any, commit: str) -> str:
    with pytest.raises(git_client.GitServiceError) as error:
        one.number_of(commit)
    return error.value.reason


def test_the_answer_of_a_list_is_counted_whole() -> None:
    gitlink = f"160000 commit {'1' * 40}       -\t".encode()
    listing = (
        b"".join(
            f"100644 blob {'1' * 40} 1\t".encode() + name + b"\0"
            for name in (b"plain", "gr\u00fc\u00df".encode(), b'a "quoted"\n\x01\xff')
        )
        + gitlink
        + "s\u00fc".encode()
        + b"\0"
    )
    files, submodules, room, used = number.records(listing)
    said = {
        "files": [[path.decode("latin-1"), kind, "a" * 64] for path, kind, _ in files],
        "submodules": [[path.decode("latin-1"), one] for path, one in submodules],
        "size": room, "used": used,
    }  # fmt: skip
    whole = len(json.dumps(said, ensure_ascii=False).encode())  # as `one_call` writes it
    assert whole <= number.answer_bytes(files, submodules) <= whole + number.ANSWER_FRAME


@pytest.mark.parametrize("count,target", [(10_001, b"a"), (2_100, b"./" * 2047 + b"a")])
def test_too_many_links_in_one_repository_are_said_with_their_number(
    repo: Any,  # noqa: F811
    count: int,
    target: bytes,
) -> None:
    one = repo()
    link = one.blob(target)
    entries = "".join(f"120000 {link}\tl{at}\n" for at in range(count))
    subprocess.run(
        ["git", "update-index", "--index-info"], cwd=one.work, input=entries.encode(), check=True
    )
    commit = one.commit()
    found = git_client.read(one.service.url, one.number, one.mark, commit, MB, 300)
    assert found.used[3] == count  # beside the README
    assert [what for what, _, _ in number.excess(found.used)] == [
        "links" if count > number.MOST_LINKS_OF_A_VERSION else "link_bytes"
    ]
    assert not found.problems and not found.links
