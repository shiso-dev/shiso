"""What SHISO gives `deploy` about a commit: its content number, whether two hold the same code,
the Python packages and the add-on folders."""

from typing import Any

import pytest

from base.tests.authority_helpers import world  # noqa: F401
from source import checking, compare, git_client, reading
from source.git_client import GitServiceError, Module, Requirement
from source.models import Commit, CommitModule
from source.tests.checking_helpers import git, number, working  # noqa: F401
from source.tests.repository_helpers import names  # noqa: F401
from source.tests.test_reading_commits import (  # noqa: F401
    SUB,
    _roles,
    commit_of,
    contents,
    followed,
    holds,
    module,
    with_sub,
)

pytestmark = pytest.mark.django_db
NUMBER = "a" * 64


@pytest.fixture
def numbers(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """What the Git service answers for each commit: a number or a reason."""
    found: dict[str, Any] = {"asked": []}

    def of(
        service: str, pk: int, mark: str, project: int, commit: str, parts: Any, seconds: int
    ) -> str:
        found["asked"].append((pk, commit, project, list(parts)))
        found.pop("during", lambda: None)()
        answer = found.get(commit, NUMBER)
        if answer in ("other_project", "no_copy", "service"):
            raise GitServiceError(answer)
        return str(answer)

    monkeypatch.setattr(git_client, "number", of)
    return found


def read(project: Any, holds: Any, found: Any = None) -> Commit:  # noqa: F811
    holds[number("one")] = found or contents()
    repository, _ = followed(project)
    checking.look(repository.pk)
    return commit_of(repository)


def test_a_submodule_of_another_project_is_refused_and_nothing_is_stored(
    world: Any,  # noqa: F811
    holds: Any,  # noqa: F811
    numbers: Any,
) -> None:
    sub = working(world.a1, address=SUB, use="submodule")
    commit = read(world.a1, holds, with_sub())
    assert commit.state == "ready"
    # What was read names a place; only a repository of this project counts for it.
    sub.delete()
    working(world.b1, address=SUB, use="submodule")
    with pytest.raises(compare.NoNumber):
        compare.content_number(commit)
    assert numbers["asked"] == []
    commit.refresh_from_db()
    assert commit.content_number == ""


def test_the_number_is_asked_once_with_the_projects_repositories(
    world: Any,  # noqa: F811
    holds: Any,  # noqa: F811
    numbers: Any,
) -> None:
    sub = working(world.a1, address=SUB, use="submodule")
    commit = read(world.a1, holds, with_sub())
    assert compare.content_number(commit) == NUMBER
    assert compare.content_number(commit_of(commit.repository)) == NUMBER
    assert numbers["asked"] == [
        (commit.repository_id, commit.number, world.a1.pk, [("oca/web", sub.pk, sub.mark)])
    ]


@pytest.mark.parametrize("reason", ["other_project", "no_copy", "service"])
def test_a_refusal_of_the_git_service_stores_nothing(
    world: Any,  # noqa: F811
    holds: Any,  # noqa: F811
    numbers: Any,
    reason: str,
) -> None:
    commit = read(world.a1, holds)
    numbers[commit.number] = reason
    with pytest.raises(GitServiceError):
        compare.content_number(commit)
    commit.refresh_from_db()
    assert commit.content_number == ""


def test_only_a_ready_commit_has_a_number(world: Any, holds: Any, numbers: Any) -> None:  # noqa: F811
    commit = read(world.a1, holds, "failed")
    with pytest.raises(compare.NoNumber):
        compare.content_number(commit)
    assert numbers["asked"] == []


def test_a_commit_that_is_read_again_meanwhile_keeps_no_number(
    world: Any,  # noqa: F811
    holds: Any,  # noqa: F811
    numbers: Any,
) -> None:
    commit = read(world.a1, holds)
    numbers["during"] = lambda: reading.ask(Commit.objects.filter(pk=commit.pk))
    with pytest.raises(compare.NoNumber):
        compare.content_number(commit)
    commit.refresh_from_db()
    assert commit.content_number == ""


def test_asking_for_a_new_reading_forgets_the_number(world: Any, holds: Any, numbers: Any) -> None:  # noqa: F811
    commit = read(world.a1, holds)
    compare.content_number(commit)
    reading.ask(Commit.objects.filter(pk=commit.pk))
    commit.refresh_from_db()
    assert commit.content_number == ""


@pytest.mark.parametrize("other,same", [(NUMBER, True), ("b" * 64, False)])
def test_same_code_is_the_content_number_not_the_commit(
    world: Any,  # noqa: F811
    holds: Any,  # noqa: F811
    numbers: Any,
    other: str,
    same: bool,
) -> None:
    holds[number("two")] = contents()
    commit = read(world.a1, holds)
    second = Commit.objects.create(
        repository=commit.repository, number=number("two"), committed_at=commit.committed_at,
        state="ready",
    )  # fmt: skip
    numbers[second.number] = other
    assert compare.same_code(commit, second) is same


def test_requirements_are_the_lines_with_their_marks(world: Any, holds: Any) -> None:  # noqa: F811
    lines = [Requirement("requirements.txt", 1, "six", "==1.0", "", []),
             Requirement("requirements.txt", 2, "", "", "", ["editable"])]  # fmt: skip
    commit = read(world.a1, holds, contents(requirements=lines))
    assert [(one["name"], one["marks"]) for one in compare.requirements(commit)] == [
        ("six", []),
        ("", ["editable"]),
    ]


def test_addons_folders_in_odoos_order_and_without_hidden_copies(world: Any, holds: Any) -> None:  # noqa: F811
    found: list[Module] = [module("addons/a"), module("b"), module("c/d/e")]
    commit = read(world.a1, holds, contents(modules=found))
    CommitModule.objects.filter(commit=commit, name="e").update(hidden=True)
    folders = compare.addons_folders(commit)
    order = CommitModule.objects.filter(commit=commit, hidden=False).order_by("position")
    assert folders == list(dict.fromkeys(one.folder.rpartition("/")[0] for one in order))
    assert "c/d" not in folders and "" in folders


def test_a_commit_that_was_not_read_gives_neither(world: Any, holds: Any) -> None:  # noqa: F811
    commit = read(world.a1, holds, "failed")
    for ask in (compare.requirements, compare.addons_folders):
        with pytest.raises(compare.NoNumber):
            ask(commit)
