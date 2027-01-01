"""What SHISO makes of a commit and its submodules, when it reads one, and who sees it."""

from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from base.tests.authority_helpers import world  # noqa: F401
from base.tests.m02_world import ensure_roles
from source import checking, git_client, reading, services
from source.git_client import (
    Contents,
    GitServiceError,
    Link,
    Module,
    Problem,
    Requirement,
    Submodule,
)
from source.models import (
    BranchCommit,
    Commit,
    CommitModule,
    CommitProblem,
    EnvironmentBranch,
    Repository,
)
from source.tests.checking_helpers import git, number, working  # noqa: F401
from source.tests.repository_helpers import api_of, names  # noqa: F401
from source.tests.test_code_screens import commits_of as commits_of
from source.tests.test_environment_branch import environment

pytestmark = pytest.mark.django_db
COMMITS = "/api/v1/models/source.commit/"
SUB = "https://git.example.com/oca/web.git"
SUB_COMMIT = number("sub")


@pytest.fixture(autouse=True)
def _roles(names: Any) -> None:  # noqa: F811
    ensure_roles()


def module(folder: str, **more: Any) -> Module:
    plain: dict[str, Any] = {
        "manifest": "__manifest__.py", "version": "18.0.1.0.0", "licence": "LGPL-3",
        "depends": ["base"], "python": [], "system": [],
    }  # fmt: skip
    return Module(folder, **(plain | more))


def contents(**parts: Any) -> Contents:
    empty: dict[str, Any] = {
        "modules": [], "links": [], "submodules": [], "requirements": [], "problems": [],
    }  # fmt: skip
    return Contents(**(empty | parts))


@pytest.fixture
def holds(git: Any, monkeypatch: pytest.MonkeyPatch) -> dict[Any, Any]:  # noqa: F811
    """By the number of a commit what the Git service reads in it: contents, or a reason."""
    found: dict[Any, Any] = {"asked": []}

    def read(
        service: str, pk: int, mark: str, commit: str, largest: int, seconds: int,
        on_branch: bool = False, folders: Any = (),
    ) -> Contents:  # fmt: skip
        found["asked"].append((pk, commit, on_branch, tuple(folders)))
        assert Repository.objects.get(pk=pk).mark == mark
        found.pop("during", lambda: None)()
        answer = found.get(commit, contents())
        if isinstance(answer, str):
            raise GitServiceError(answer)
        assert isinstance(answer, Contents)
        return answer

    monkeypatch.setattr(git_client, "read", read)
    return found


def followed(project: Any, **fields: Any) -> tuple[Repository, Any]:
    """The main repository, and an environment that follows its branch `main`."""
    repository, env = working(project, **fields), environment(project)
    checking.look(repository.pk)
    EnvironmentBranch.objects.create(environment=env, branch=repository.branches.get(name="main"))
    return repository, env


def commit_of(repository: Repository, title: str = "one") -> Commit:
    return Commit.objects.get(repository=repository, number=number(title))


def problems(commit: Commit) -> dict[str, tuple[str, bool]]:
    return {one.file: (one.kind, one.stops) for one in CommitProblem.objects.filter(commit=commit)}


def with_sub(**more: Any) -> Contents:
    return contents(submodules=[Submodule("oca/web", SUB, SUB_COMMIT)], **more)


# --- which commits are read ---


def test_only_the_newest_commit_of_a_followed_branch_is_read_and_once(
    world: Any,  # noqa: F811
    git: Any,  # noqa: F811
    holds: Any,
) -> None:
    git.branches = {"main": ["two", "one"], "other": ["three"]}
    holds[number("two")] = contents(modules=[module("shop")])
    repository, _ = followed(world.a1)
    assert holds["asked"] == []
    checking.look(repository.pk)
    checking.look(repository.pk)
    assert holds["asked"] == [(repository.pk, number("two"), False, ())]
    assert commit_of(repository, "two").state == "ready"
    assert {commit_of(repository, one).state for one in ("one", "three")} == {"unread"}
    assert list(CommitModule.objects.values_list("name", "folder")) == [("shop", "shop")]


def test_opening_a_commit_has_it_read_with_the_next_look(world: Any, holds: Any) -> None:  # noqa: F811
    repository = working(world.a1)
    checking.look(repository.pk)
    commit, boss = commit_of(repository), api_of("boss")
    assert commit.state == "unread" and checking.due() == 0
    assert boss.get(COMMITS).json()["results"][0]["state"] == "unread"  # a list opens nothing
    row = boss.get(f"{COMMITS}{commit.pk}").json()
    assert (row["state"], row["reading"]) == ("reading", True)
    assert checking.due() == 1
    checking.look(repository.pk)
    row = boss.get(f"{COMMITS}{commit.pk}").json()
    assert (row["state"], row["reading"]) == ("ready", False)
    assert checking.due() == 0


@pytest.mark.parametrize("reason", ["time", "contents", "answer", "commit_gone", "failed"])
def test_a_commit_that_cannot_be_read_stops_a_deploy_and_is_not_tried_for_ever(
    world: Any,  # noqa: F811
    holds: Any,
    reason: str,
) -> None:
    holds[number("one")] = reason
    repository, _ = followed(world.a1)
    for _ in range(3):
        assert checking.look(repository.pk) == "works"
    assert len(holds["asked"]) == 1
    commit = commit_of(repository)
    assert commit.state == "problems"
    assert problems(commit) == {"": ("unreadable", True)}


@pytest.mark.parametrize("reason", ["busy", "service"])
def test_a_service_that_does_not_answer_says_nothing_about_the_commit(
    world: Any,  # noqa: F811
    holds: Any,
    reason: str,
) -> None:
    holds[number("one")] = reason
    repository, _ = followed(world.a1)
    checking.look(repository.pk)
    assert commit_of(repository).state == "reading"
    del holds[number("one")]
    checking.look(repository.pk)
    assert commit_of(repository).state == "ready"


# --- submodules ---


def test_a_submodule_of_another_client_is_as_unknown_as_one_that_nobody_has(
    world: Any,  # noqa: F811
    holds: Any,
) -> None:
    holds[number("one")] = with_sub()
    repository, _ = followed(world.a1)
    checking.look(repository.pk)
    boss, commit = api_of("boss"), commit_of(repository)

    def shown() -> Any:
        row = boss.get(f"{COMMITS}{commit.pk}").json()
        return row["state"], row["problems"], row["submodules"]

    before = shown()
    assert before[0] == "waiting"
    (problem,) = before[1]
    assert problem["file"] == "oca/web" and "git.example.com/oca/web" in problem["text"]
    foreign = working(world.b1, address=SUB, use="submodule")
    working(world.a2, address=SUB, use="submodule")  # the same client, another project
    checking.look(repository.pk)
    assert shown() == before
    assert foreign.pk not in {one[0] for one in holds["asked"]}


def test_a_submodule_that_is_fetched_after_the_main_repository_ends_the_waiting(
    world: Any,  # noqa: F811
    holds: Any,
) -> None:
    holds[number("one")] = with_sub(modules=[module("shop")])
    holds[SUB_COMMIT] = "no_copy"
    repository, _ = followed(world.a1)
    sub = Repository(project=world.a1, address=SUB, use="submodule")
    services.add(None, sub)
    checking.look(repository.pk)
    commit = commit_of(repository)
    assert commit.state == "waiting"
    assert not CommitProblem.objects.filter(commit=commit).exists()  # it is no fact of the commit
    asked = len(holds["asked"])
    checking.look(repository.pk)
    assert len(holds["asked"]) == asked  # nothing has changed, so nobody asks

    holds[SUB_COMMIT] = contents(modules=[module("web_x")])
    Repository.objects.filter(pk=sub.pk).update(state="works")
    checking.look(sub.pk)
    assert commit_of(repository).state == "reading"
    checking.look(repository.pk)
    assert commit_of(repository).state == "ready"
    assert (sub.pk, SUB_COMMIT, True, ()) in holds["asked"]
    folders = CommitModule.objects.order_by("position").values_list("folder", flat=True)
    assert list(folders) == ["shop", "oca/web/web_x"]


def test_a_commit_that_is_only_in_a_pull_request_stops_a_deploy(world: Any, holds: Any) -> None:  # noqa: F811
    holds[number("one")], holds[SUB_COMMIT] = with_sub(), "loose"
    working(world.a1, address=SUB, use="submodule")
    repository, _ = followed(world.a1)
    checking.look(repository.pk)
    commit = commit_of(repository)
    row = api_of("boss").get(f"{COMMITS}{commit.pk}").json()
    assert row["state"] == "waiting"
    (problem,) = row["problems"]
    assert problem["text"] == (
        f"The submodule's commit {SUB_COMMIT[:7]} is on no branch or tag of "
        "git.example.com/oca/web."
    )
    assert "Add the fork as its own repository" in problem["what_to_do"]


def test_a_problem_is_not_hidden_by_a_missing_submodule(world: Any, holds: Any) -> None:  # noqa: F811
    lfs = Problem("lfs", "shop/logo.png", "shop", 1, 0)
    holds[number("one")] = with_sub(modules=[module("shop")], problems=[lfs])
    repository, _ = followed(world.a1)
    checking.look(repository.pk)
    commit = commit_of(repository)
    assert commit.state == "problems"
    row = api_of("boss").get(f"{COMMITS}{commit.pk}").json()
    assert [one["effect"] for one in row["problems"]] == ["Stops a deploy"] * 2
    checking.look(working(world.a1, address=SUB, use="submodule").pk)  # it is fetched
    assert commit_of(repository).state == "reading"


def test_a_repository_that_fails_is_not_asked_sooner_for_a_commit(world: Any, holds: Any) -> None:  # noqa: F811
    repository, _ = followed(world.a1)
    later = timezone.now() + timedelta(minutes=50)
    Repository.objects.filter(pk=repository.pk).update(failures=5, next_look_at=later)
    assert api_of("boss").get(f"{COMMITS}{commit_of(repository).pk}").status_code == 200
    repository.refresh_from_db()
    assert repository.next_look_at == later


@pytest.mark.parametrize("change", ["moved", "deleted"])
def test_a_submodule_that_goes_puts_the_commit_back_to_waiting(
    world: Any,  # noqa: F811
    holds: Any,
    change: str,
) -> None:
    holds[number("one")] = with_sub()
    sub = working(world.a1, address=SUB, use="submodule")
    repository, _ = followed(world.a1)
    checking.look(repository.pk)
    assert commit_of(repository).state == "ready"
    api, of = api_of("boss"), f"/api/v1/models/source.repository/{sub.pk}"
    if change == "moved":
        assert api.patch(of, {"address": "https://git.example.com/o/x"}, format="json").status_code
    else:
        assert api.delete(of).status_code == 204
    assert commit_of(repository).state != "ready"
    checking.look(repository.pk)
    assert commit_of(repository).state == "waiting"


def test_a_change_during_the_reading_is_not_lost(world: Any, holds: Any) -> None:  # noqa: F811
    holds[number("one")] = with_sub()
    repository, _ = followed(world.a1)

    def during() -> None:
        working(world.a1, address=SUB, use="submodule")
        reading.ask_again(world.a1.pk)

    holds["during"] = during
    checking.look(repository.pk)
    assert commit_of(repository).state == "reading"
    checking.look(repository.pk)
    assert commit_of(repository).state == "ready"


def test_the_address_of_a_submodule_may_begin_at_the_main_repository(world: Any, holds: Any):  # noqa: F811
    relative = Submodule("oca/web", "../../oca/web.git", SUB_COMMIT)
    holds[number("one")] = contents(submodules=[relative])
    working(world.a1, address=SUB, use="submodule")
    repository, _ = followed(world.a1)  # git@git.example.com:acme/x.git
    checking.look(repository.pk)
    assert commit_of(repository).state == "ready"
    holds[number("one")] = contents(submodules=[Submodule("a", "../../../../x", SUB_COMMIT)])
    Commit.objects.update(state="reading")
    checking.look(repository.pk)
    assert problems(commit_of(repository)) == {"a": ("submodule_address", True)}


def test_a_submodule_in_a_submodule_stops_a_deploy_and_both_are_named(
    world: Any,  # noqa: F811
    holds: Any,
) -> None:
    holds[number("one")] = with_sub()
    holds[SUB_COMMIT] = contents(
        submodules=[Submodule("deep/x", "https://git.example.com/x", SUB_COMMIT)],
        problems=[Problem("submodule_address", "other", "", 1, 0)],
    )
    working(world.a1, address=SUB, use="submodule")
    repository, _ = followed(world.a1)
    checking.look(repository.pk)
    commit = commit_of(repository)
    assert commit.state == "problems"
    assert problems(commit) == {
        "oca/web/deep/x": ("submodule_nested", True),
        "oca/web/other": ("submodule_nested", True),
    }
    texts = CommitProblem.objects.values_list("text", flat=True)
    assert all("oca/web" in text for text in texts) and any("deep/x" in text for text in texts)


# --- modules, in the order Odoo gets them ---


def read_with(world: Any, holds: Any, main: Contents, sub: Contents | None = None) -> Commit:  # noqa: F811
    holds[number("one")] = main
    if sub:
        holds[SUB_COMMIT] = sub
        working(world.a1, address=SUB, use="submodule")
    repository, _ = followed(world.a1)
    checking.look(repository.pk)
    return commit_of(repository)


def loaded(commit: Commit) -> list[tuple[str, bool]]:
    rows = CommitModule.objects.filter(commit=commit).order_by("position")
    return [(one.folder, one.hidden) for one in rows]


def test_the_first_copy_of_a_module_wins_and_the_main_repository_comes_first(
    world: Any,  # noqa: F811
    holds: Any,
) -> None:
    commit = read_with(
        world,
        holds,
        with_sub(modules=[module("z/shop"), module("a/crm")]),
        contents(modules=[module("shop"), module("web_x")]),
    )
    assert loaded(commit) == [
        ("a/crm", False), ("z/shop", False), ("oca/web/shop", True), ("oca/web/web_x", False),
    ]  # fmt: skip
    assert problems(commit) == {"oca/web/shop": ("hidden", False)}
    assert commit.state == "ready"  # a remark stops nothing


def test_folders_that_start_with_a_dot_count_only_through_links(world: Any, holds: Any) -> None:  # noqa: F811
    main = contents(
        submodules=[Submodule(".repos/web", SUB, SUB_COMMIT)],
        modules=[module(".old/gone")],
        links=[
            Link("addons/web_x", ".repos/web", "web_x", False),
            Link("addons/twice", ".repos/web", "web_x", False),
        ],
        problems=[Problem("compiled", ".old/gone/x.pyc", ".old/gone", 1, 0)],
    )
    sub = contents(
        modules=[module("web_x"), module("web_y")],
        problems=[
            Problem("compiled", "web_x/a.pyc", "web_x", 1, 0),
            Problem("compiled", "web_y/a.pyc", "web_y", 1, 0),
        ],
    )
    commit = read_with(world, holds, main, sub)
    # The same folder twice is one copy under two names, as Odoo sees it.
    assert loaded(commit) == [("addons/twice", False), ("addons/web_x", False)]
    assert problems(commit) == {".repos/web/web_x/a.pyc": ("compiled", True)}


def test_links_back_to_the_module_itself_are_no_second_copy(world: Any, holds: Any) -> None:  # noqa: F811
    link = Link("setup/shop/odoo/addons/shop", "", "shop", False)
    commit = read_with(world, holds, contents(modules=[module("shop")], links=[link]))
    assert loaded(commit) == [("shop", False)]
    assert problems(commit) == {}


def test_a_link_to_a_folder_of_links_leads_on(world: Any, holds: Any) -> None:  # noqa: F811
    links = [
        Link("addons", "", ".addons", False),
        Link(".addons/web_x", "", ".repos/web_x", False),
        Link("up/all", "", "", False),  # above itself: ends, and adds no copy
    ]
    commit = read_with(world, holds, contents(modules=[module(".repos/web_x")], links=links))
    assert [name for name, hidden in loaded(commit) if not hidden] == ["addons/web_x"]
    assert len(loaded(commit)) == 1


def test_no_number_of_links_hides_a_module(world: Any, holds: Any) -> None:  # noqa: F811
    links = [
        Link("addons", "", ".a", False),
        Link(".a/sub", "", ".b", False),
        Link(".b/shop", "", ".c/shop", False),
        Link("one/two", "", "two", False),  # two folders that lead to each other
        Link("two/one", "", "one", False),
    ]
    compiled = Problem("compiled", ".c/shop/x.pyc", ".c/shop", 1, 0)
    main = contents(modules=[module(".c/shop"), module("two/m")], links=links, problems=[compiled])
    commit = read_with(world, holds, main)
    assert ("addons/sub/shop", False) in loaded(commit)
    assert problems(commit)[".c/shop/x.pyc"] == ("compiled", True)
    assert commit.state == "problems"


def test_a_module_that_links_to_its_own_folder_hides_no_other(world: Any, holds: Any) -> None:  # noqa: F811
    links = [Link("shop/up", "", "", True), Link("web_x", "", ".repos/web_x", True)]
    main = contents(modules=[module("shop"), module(".repos/web_x")], links=links)
    assert loaded(read_with(world, holds, main)) == [("shop", False), ("web_x", False)]


def test_a_link_into_a_module_of_a_submodule_stops_a_deploy(world: Any, holds: Any) -> None:  # noqa: F811
    links = [Link("addons/x", "oca/web", "outer/x", False)]
    commit = read_with(world, holds, with_sub(links=links), contents(modules=[module("outer")]))
    assert problems(commit) == {"addons/x": ("link_nested", True)}
    assert commit.state == "problems"


def test_a_submodule_can_be_one_module(world: Any, holds: Any) -> None:  # noqa: F811
    commit = read_with(world, holds, with_sub(), contents(modules=[module("")]))
    assert loaded(commit) == [("oca/web", False)]
    assert CommitModule.objects.get().name == "web"


def test_folders_that_modules_link_into_are_checked_like_modules(world: Any, holds: Any) -> None:  # noqa: F811
    links = [Link("shop/lib", "oca/web", "shared", True), Link("docs/l", "oca/web", "d", False)]
    read_with(world, holds, with_sub(modules=[module("shop")], links=links), contents())
    assert holds["asked"][-1][3] == ("shared",)


# --- Python packages ---


def test_requirements_next_to_modules_are_read_with_their_remarks(world: Any, holds: Any) -> None:  # noqa: F811
    lines = [
        Requirement("requirements.txt", 1, "zeep", "==4.2", "", []),
        Requirement("requirements.txt", 2, "", "", "", ["bad"]),
        Requirement("tools/requirements.txt", 1, "black", "", "", ["unpinned"]),
        Requirement(".old/requirements.txt", 1, "old", "", "", ["unpinned"]),
        Requirement("a/requirements.txt", 3, "", "", "", ["index"]),
    ]
    needs = module("a/shop", python=["Zeep", "xl_rd>=1"])
    sub = contents(
        modules=[module("web_x", python=["xl-rd"])],
        requirements=[Requirement("web_x/requirements.txt", 1, "lxml", ">=5", "", ["unpinned"])],
    )
    commit = read_with(world, holds, with_sub(modules=[needs], requirements=lines), sub)
    assert commit.state == "ready"
    found = {(one.kind, one.file) for one in CommitProblem.objects.all()}
    assert found == {
        ("line_bad", "requirements.txt, line 2"),
        ("line_index", "a/requirements.txt, line 3"),
        ("line_unpinned", "oca/web/web_x/requirements.txt, line 1"),
        ("package_unnamed", "a/shop"),
    }
    row = api_of("boss").get(f"{COMMITS}{commit.pk}").json()
    assert [(one["package"], one["rule"]) for one in row["python_packages"]] == [
        ("lxml", ">=5"), ("xl_rd", ""), ("zeep", "==4.2"),
    ]  # fmt: skip
    asked = {one["package"]: one["asked_by"] for one in row["python_packages"]}
    assert asked["zeep"] == "requirements.txt, shop" and asked["xl_rd"] == "shop, web_x"


def test_a_package_that_odoo_itself_needs_is_no_remark(world: Any, holds: Any) -> None:  # noqa: F811
    asked = ["requests", "Cryptography", "python_dateutil", "pyjwt", "lxml>=99"]
    read_with(world, holds, contents(modules=[module("shop", python=asked)]))
    found = CommitProblem.objects.filter(kind="package_unnamed").values_list("text", flat=True)
    # one with a version of its own is not surely the one that Odoo brings
    assert {text.split("package ")[1].split(",")[0] for text in found} == {"pyjwt", "lxml>=99"}


def test_requirements_beside_links_count(world: Any, holds: Any) -> None:  # noqa: F811
    links = [Link("addons/web_x", "", ".repos/web_x", False)]
    line = Requirement("addons/requirements.txt", 1, "xlrd", "==1.2", "", [])
    main = contents(modules=[module(".repos/web_x")], links=links, requirements=[line])
    commit = read_with(world, holds, main)
    assert [one["name"] for one in commit.requirements] == ["xlrd"]


def test_a_text_names_a_few_modules_and_rows_have_an_end(
    world: Any,  # noqa: F811
    holds: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    modules = [module(f"m{at:03}", python=["pyjwt"]) for at in range(200)]
    commit = read_with(world, holds, contents(modules=modules))
    assert "and 195 more" in CommitProblem.objects.get(commit=commit).text
    monkeypatch.setattr(reading, "MOST_PROBLEMS", 1)
    lines = [Requirement("requirements.txt", at, "xlrd", "", "", ["unpinned"]) for at in range(2)]
    holds[number("one")] = contents(modules=[module("shop")], requirements=lines)
    Commit.objects.filter(pk=commit.pk).update(state="reading")
    checking.look(commit.repository_id)
    assert problems(commit) == {"": ("unreadable", True)}


# --- what depends on the environment, and who sees it ---


@pytest.fixture
def versions(monkeypatch: pytest.MonkeyPatch) -> dict[int, str]:
    from source import commit_problems

    known: dict[int, str] = {}
    monkeypatch.setattr(
        commit_problems, "versions_of", lambda envs, request: {e.pk: known[e.pk] for e in envs}
    )
    return known


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("18.0", {"crm": "17.0"}), ("17.0", {"shop": "18.0"}),
        ("19.0", {"shop": "18.0", "crm": "17.0", "old": "__openerp__.py"}),
        ("", {}), ("17.0, 18.0", {}),
    ],
)  # fmt: skip
def test_a_module_for_another_odoo_gets_a_remark(
    world: Any,  # noqa: F811
    holds: Any,
    versions: Any,
    version: str,
    expected: Any,
) -> None:
    modules = [
        module("shop"), module("crm", version="17.0.1.0.0"), module("free", version="1.2"),
        module("old", version="", manifest="__openerp__.py"),
    ]  # fmt: skip
    commit = read_with(world, holds, contents(modules=modules))
    env = EnvironmentBranch.objects.get().environment
    versions[env.pk] = version
    row = api_of("boss").get(f"{COMMITS}{commit.pk}").json()
    texts = [one["text"] for one in row["problems"]]
    assert len(texts) == len(expected)
    for name, word in expected.items():
        assert any(name in text and word in text and env.name in text for text in texts)
    assert {one["effect"] for one in row["problems"]} <= {"Remark"}
    assert row["state"] == "ready"


def test_a_remark_names_no_environment_the_person_may_not_see(
    world: Any,  # noqa: F811
    holds: Any,
    versions: Any,
) -> None:
    commit = read_with(world, holds, contents(modules=[module("shop")]))
    env = EnvironmentBranch.objects.get().environment
    other = environment(world.a1, "staging")
    versions[env.pk] = versions[other.pk] = "17.0"
    person = api_of("dev", "developer", environment=other)
    answer = person.get(f"{COMMITS}{commit.pk}")
    assert answer.status_code == 200 and answer.json()["problems"] == []
    assert env.name not in answer.content.decode()


def test_nobody_of_another_client_sees_modules_or_problems(world: Any, holds: Any) -> None:  # noqa: F811
    main = contents(
        modules=[module("shop-of-a")], problems=[Problem("lfs", "shop-of-a/x", "shop-of-a", 1, 0)]
    )
    commit = read_with(world, holds, main)
    mine, theirs = (
        api_of("a-dev", "developer", project=world.a1),
        api_of("b-dev", "developer", project=world.b1),
    )
    row = mine.get(f"{COMMITS}{commit.pk}").json()
    assert row["modules"][0]["folder"] == "shop-of-a" and row["problems"][0]["file"]
    assert theirs.get(f"{COMMITS}{commit.pk}").status_code == 404
    assert "shop-of-a" not in theirs.get(COMMITS).content.decode()
    assert Commit.objects.get(pk=commit.pk).state == "problems"
    people = (mine, theirs, api_of("boss"))
    for model in ("source.commitmodule", "source.commitproblem"):  # no address of their own
        for person in people:
            assert person.get(f"/api/v1/models/{model}/").status_code == 404


def test_a_stranger_cannot_have_a_commit_read(world: Any, holds: Any) -> None:  # noqa: F811
    repository = working(world.a1)
    checking.look(repository.pk)
    commit = commit_of(repository)
    stranger = api_of("b-dev", "developer", project=world.b1)
    assert stranger.get(f"{COMMITS}{commit.pk}").status_code == 404
    assert commit_of(repository).state == "unread"


# --- the page and the list ---


def test_the_list_says_which_commits_have_problems(world: Any, holds: Any) -> None:  # noqa: F811
    stops = contents(problems=[Problem("lfs", "shop/x", "shop", 1, 0)], modules=[module("shop")])
    commit = read_with(world, holds, stops)
    boss = api_of("boss")
    (row,) = boss.get(f"{COMMITS}?state=problems").json()["results"]
    assert (row["id"], row["state_label"]) == (commit.pk, "Has problems")
    assert "modules" not in row and "problems" not in row
    assert boss.get(f"{COMMITS}?state=ready").json()["results"] == []


def test_the_rows_go_with_their_commit(world: Any, holds: Any) -> None:  # noqa: F811
    stops = contents(problems=[Problem("lfs", "shop/x", "shop", 1, 0)], modules=[module("shop")])
    commit = read_with(world, holds, stops)
    BranchCommit.objects.filter(commit=commit).delete()
    checking.prune_commits()
    assert not CommitModule.objects.exists() and not CommitProblem.objects.exists()


def test_a_page_asks_the_same_number_of_questions_for_many_modules(
    world: Any,  # noqa: F811
    holds: Any,
    django_assert_max_num_queries: Callable[..., Any],
) -> None:
    commit = read_with(world, holds, contents(modules=[module(f"m{n}") for n in range(60)]))
    boss = api_of("boss")
    boss.get(f"{COMMITS}{commit.pk}")
    with django_assert_max_num_queries(25):
        assert len(boss.get(f"{COMMITS}{commit.pk}").json()["modules"]) == 60


def test_the_time_of_a_reading_is_part_of_the_claim(world: Any, holds: Any) -> None:  # noqa: F811
    claim = checking.claim_one(working(world.a1).pk)
    assert claim and claim.seconds >= reading.READ_SECONDS
    until = Repository.objects.get().looking_until
    assert until and (until - timezone.now()).total_seconds() > claim.seconds
