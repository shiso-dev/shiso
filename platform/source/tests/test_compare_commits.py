"""`compare(old, new)`: what `deploy` ticks modules from. Whatever cannot be judged is the answer
"everything is new", never a shorter list."""

from typing import Any

import pytest

from base.tests.authority_helpers import world  # noqa: F401
from source import compare, git_client
from source.git_client import GitServiceError, Requirement
from source.git_service.rules import Side
from source.models import Commit
from source.tests.checking_helpers import git, number, working  # noqa: F401
from source.tests.repository_helpers import names  # noqa: F401
from source.tests.test_compare import read
from source.tests.test_reading_commits import (  # noqa: F401
    SUB,
    _roles,
    contents,
    holds,
    module,
    with_sub,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def service(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """What the Git service answers: the changed files by module, or a reason."""
    found: dict[str, Any] = {"answer": {}, "asked": []}

    def of(
        url: str, pk: int, mark: str, project: int, old: Side, new: Side, seconds: int
    ) -> dict[str, list[str]]:
        found["asked"].append((old, new))
        if isinstance(found["answer"], str):
            raise GitServiceError(found["answer"])
        answer: dict[str, list[str]] = found["answer"]
        return answer

    monkeypatch.setattr(git_client, "compare", of)
    return found


def second(world: Any, holds: Any, old: Commit, found: Any) -> Commit:  # noqa: F811
    """Another commit of the same repository, read."""
    from source import reading

    holds[number("two")] = found
    commit = Commit.objects.create(
        repository=old.repository, number=number("two"), committed_at=old.committed_at
    )
    reading.ask(Commit.objects.filter(pk=commit.pk))
    reading.read_due(old.repository)
    commit.refresh_from_db()
    assert commit.state == "ready"
    return commit


def versions(rows: Any) -> list[tuple[str, str, str]]:
    return [(one.name, one.old_version, one.new_version) for one in rows]


def test_added_removed_and_changed_modules_with_both_versions(
    world: Any,  # noqa: F811
    holds: Any,  # noqa: F811
    service: Any,
) -> None:
    before = [module("gone"), module("kept"), module("bumped"), module("edited")]
    old = read(world.a1, holds, contents(modules=before))
    after = [module("kept"), module("edited"), module("fresh"),
             module("bumped", version="18.0.2.0.0")]  # fmt: skip
    new = second(world, holds, old, contents(modules=after))
    service["answer"] = {"edited": ["models/m.py"]}
    found = compare.compare(old, new)
    assert found.everything_new == ""
    assert versions(found.added) == [("fresh", "", "18.0.1.0.0")]
    assert versions(found.removed) == [("gone", "18.0.1.0.0", "")]
    assert versions(found.changed) == [
        ("bumped", "18.0.1.0.0", "18.0.2.0.0"),
        ("edited", "18.0.1.0.0", "18.0.1.0.0"),
    ]
    assert [one.files for one in found.changed] == [[], ["models/m.py"]]
    assert not found.addons_folders_changed and found.packages == []
    [(asked_old, asked_new)] = service["asked"]
    assert (asked_old.commit, asked_new.commit) == (old.number, new.number)
    assert asked_old.folders == ["bumped", "edited", "kept"]


def test_changed_python_lines_and_addons_folders(
    world: Any,  # noqa: F811
    holds: Any,  # noqa: F811
    service: Any,
) -> None:
    def lines(*rules: tuple[str, str]) -> list[Requirement]:
        return [Requirement("requirements.txt", n, name, rule, "", [])
                for n, (name, rule) in enumerate(rules, 1)]  # fmt: skip

    old = read(
        world.a1,
        holds,
        contents(modules=[module("a/shop")], requirements=lines(("six", "==1"), ("old", "==1"))),
    )
    new = second(
        world,
        holds,
        old,
        contents(modules=[module("b/shop")], requirements=lines(("six", "==2"), ("new", ""))),
    )
    found = compare.compare(old, new)
    assert [(one.name, one.old_rule, one.new_rule) for one in found.packages] == [
        ("new", None, ""),
        ("old", "==1", None),
        ("six", "==1", "==2"),
    ]
    assert found.addons_folders_changed


@pytest.mark.parametrize(
    "reason", ["contents", "odd_entry", "commit_gone", "loose", "time", "submodules", "answer"]
)
def test_what_the_git_service_cannot_judge_is_everything_new(
    world: Any,  # noqa: F811
    holds: Any,  # noqa: F811
    service: Any,
    reason: str,
) -> None:
    old = read(world.a1, holds, contents(modules=[module("shop")]))
    new = second(world, holds, old, contents(modules=[module("shop")]))
    service["answer"] = reason
    found = compare.compare(old, new)
    assert found.everything_new and versions(found.added) == [("shop", "", "18.0.1.0.0")]
    assert found.removed == [] and found.changed == [] and found.addons_folders_changed


@pytest.mark.parametrize("reason", ["busy", "service", "no_copy", "failed"])
def test_what_says_nothing_about_the_commits_is_an_error(
    world: Any,  # noqa: F811
    holds: Any,  # noqa: F811
    service: Any,
    reason: str,
) -> None:
    old = read(world.a1, holds, contents(modules=[module("shop")]))
    new = second(world, holds, old, contents(modules=[module("shop")]))
    service["answer"] = reason
    with pytest.raises(GitServiceError):
        compare.compare(old, new)


def test_an_unknown_old_commit_is_everything_new(
    world: Any,  # noqa: F811
    holds: Any,  # noqa: F811
    service: Any,
) -> None:
    lines = [Requirement("requirements.txt", 1, "six", "==1", "", [])]
    new = read(world.a1, holds, contents(modules=[module("shop")], requirements=lines))
    unread = Commit.objects.create(
        repository=new.repository, number=number("two"), committed_at=new.committed_at
    )
    elsewhere = read(world.b1, holds)
    for old in (None, unread, elsewhere):
        found = compare.compare(old, new)
        assert found.everything_new, old
        assert [one.name for one in found.added] == ["shop"]
        assert [(one.name, one.new_rule) for one in found.packages] == [("six", "==1")]
    assert service["asked"] == []
    with pytest.raises(compare.NoNumber):
        compare.compare(new, unread)


def test_an_old_submodule_that_is_no_longer_the_projects_is_everything_new(
    world: Any,  # noqa: F811
    holds: Any,  # noqa: F811
    service: Any,
) -> None:
    sub = working(world.a1, address=SUB, use="submodule")
    old = read(world.a1, holds, with_sub())
    new = second(world, holds, old, contents())
    sub.delete()
    assert compare.compare(old, new).everything_new
    assert service["asked"] == []


def test_too_many_folders_to_ask_about_are_everything_new(
    world: Any,  # noqa: F811
    holds: Any,  # noqa: F811
    service: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old = read(world.a1, holds, contents(modules=[module("shop")]))
    new = second(world, holds, old, contents(modules=[module("shop")]))
    monkeypatch.setattr(compare, "LARGEST_QUESTION", 1)
    assert compare.compare(old, new).everything_new
    assert service["asked"] == []


def test_a_folder_too_long_to_ask_about_is_everything_new(
    world: Any,  # noqa: F811
    holds: Any,  # noqa: F811
    service: Any,
) -> None:
    deep = "d" * 400 + "/" + "e" * 400 + "/shop"
    old = read(world.a1, holds, contents(modules=[module(deep)]))
    new = second(world, holds, old, contents(modules=[module(deep)]))
    assert compare.compare(old, new).everything_new
    assert service["asked"] == []
