"""What the screens of branches and commits read: the tab Code of an environment, the tab Branches
of a repository and the list Commits, for each role and for a person of another client."""

from datetime import timedelta
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from base.tests.authority_helpers import world  # noqa: F401
from base.tests.m02_world import ensure_roles
from base.view_engine.declarations import walk
from base.view_engine.registry import declarations
from source.models import Branch, BranchCommit, Commit, Repository
from source.tests.repository_helpers import api_of, confirmed, names, of  # noqa: F401
from source.tests.test_environment_branch import CHOSEN, MODELS, choose, environment

pytestmark = pytest.mark.django_db
ENVIRONMENT = "/api/v1/models/tenancy.environment/"
CODE = (
    "code_repository", "branch_choice", "newest_commit", "newest_commit_state", "code_state",
    "code_reached_at", "running_commit", "code_commits",
)  # fmt: skip
NO_REPOSITORY = {
    "id": None, "branch": None, "name": "", "gone": False, "repository": None,
    "has_branches": False, "can_choose": True,
}  # fmt: skip


@pytest.fixture(autouse=True)
def _roles(names: Any) -> None:  # noqa: F811
    ensure_roles()


def branch_with(project: Any, name: str, titles: list[str], **fields: Any) -> Branch:
    """A branch whose newest commit is the first title."""
    repository = Repository.objects.filter(project=project, use="main").first()
    repository = repository or confirmed(project)
    commits = [
        Commit.objects.create(
            repository=repository,
            number=f"{name}{title}".encode().hex()[-40:].rjust(40, "a"),
            title=title,
            author="Ali",
            committed_at=timezone.now(),
        )  # fmt: skip
        for title in reversed(titles)
    ]
    branch = Branch.objects.create(
        repository=repository, name=name, commit=commits[-1].number, **fields
    )
    BranchCommit.objects.bulk_create(BranchCommit(branch=branch, commit=one) for one in commits)
    return branch


def code(api: Any, env: Any) -> dict[str, Any]:
    row = api.get(f"{ENVIRONMENT}{env.pk}").json()
    return {name: row[name] for name in CODE}


def short(commit: Commit) -> str:
    return f"{commit.number[:7]} · {commit.title}"


def commits_of(branch: Branch) -> str:
    """With the repository, so that the list stays there when its filter by branch is removed."""
    return f"/commits?repository={branch.repository_id}&branch={branch.pk}"


def test_the_tab_code_shows_branch_and_newest_commit(world: Any) -> None:  # noqa: F811
    boss, env = api_of("boss"), environment(world.a1)
    main = branch_with(world.a1, "main", ["Add VAT report", "Fix invoice layout"])
    repository = main.repository
    before = code(boss, env)
    assert before["code_repository"] == [
        {"name": repository.address, "href": f"/repositories/{repository.pk}"}
    ]
    assert before["branch_choice"] == {
        "id": None, "branch": None, "name": "", "gone": False, "repository": repository.pk,
        "has_branches": True, "can_choose": True,
    }  # fmt: skip
    assert (before["newest_commit"], before["code_commits"]) == (None, None)
    made = choose(boss, env, main).json()
    after = code(boss, env)
    assert after["branch_choice"] == before["branch_choice"] | {
        "id": made["id"], "branch": main.pk, "name": "main",
    }  # fmt: skip
    newest = Commit.objects.get(number=main.commit)
    assert after["newest_commit"] == [{"name": short(newest), "href": f"/commits/{newest.pk}"}]
    assert after["running_commit"] == "Not known"
    assert after["code_commits"] == [{"name": "All 2", "href": commits_of(main)}]
    Branch.objects.filter(pk=main.pk).update(gone_since=timezone.now())
    gone = code(boss, env)["branch_choice"]
    assert (gone["gone"], gone["has_branches"]) == (True, False)
    assert boss.patch(f"{CHOSEN}{made['id']}", {"branch": None}, format="json").status_code == 400


def test_the_list_of_environments_does_not_carry_the_code(world: Any) -> None:  # noqa: F811
    assert "branch_choice" not in api_of("boss").get(ENVIRONMENT).json()["results"][0]


def test_who_may_choose_the_branch(world: Any) -> None:  # noqa: F811
    env, main = environment(world.a1), branch_with(world.a1, "main", ["One"])
    developer = api_of("dev", "developer", project=world.a1)
    consultant = api_of("con", "functional_consultant", client=world.a)
    assert code(developer, env)["branch_choice"]["can_choose"] is True
    assert code(consultant, env)["branch_choice"]["can_choose"] is False
    assert choose(consultant, env, main).status_code == 403
    assert choose(developer, env, main).status_code == 201
    assert code(consultant, env)["newest_commit"][0]["name"].endswith(" · One")


def test_a_submodule_alone_gives_no_code(world: Any) -> None:  # noqa: F811
    confirmed(world.a1, use="submodule")
    assert code(api_of("boss"), environment(world.a1))["branch_choice"] == NO_REPOSITORY


def test_without_a_repository_only_who_can_add_one_is_told(world: Any) -> None:  # noqa: F811
    env = environment(world.a1)
    for api in (api_of("boss"), api_of("dev", "developer", project=world.a1)):
        shown = code(api, env)
        assert shown.pop("branch_choice") == NO_REPOSITORY
        assert set(shown.values()) == {None}
    consultant = api_of("con", "functional_consultant", client=world.a)
    assert set(code(consultant, env).values()) == {None}
    confirmed(world.a1)
    assert code(consultant, env)["branch_choice"]["can_choose"] is False


def test_the_tab_code_says_since_when_the_host_is_not_reached(world: Any) -> None:  # noqa: F811
    boss, env = api_of("boss"), environment(world.a1)
    main = branch_with(world.a1, "main", ["Add VAT report"])
    choose(boss, env, main)
    then = timezone.now() - timedelta(days=4)
    rows = Repository.objects.filter(pk=main.repository_id)
    rows.update(state="works", reached_at=then)
    assert (code(boss, env)["code_state"], code(boss, env)["code_reached_at"]) == (None, None)
    rows.update(state="unreachable")
    shown = code(boss, env)
    assert shown["code_state"] == "unreachable"
    assert parse_datetime(shown["code_reached_at"]) == then
    form = declarations()["tenancy.Environment"].form
    tab = next(node for node in form.children if node.key == "code")
    assert [node.key for node in walk(tab)][3:7] == [
        "newest_commit", "newest_commit_state", "code_state", "code_reached_at",
    ]  # fmt: skip


def test_a_list_names_the_records_an_address_narrows_it_to(world: Any) -> None:  # noqa: F811
    boss, main = api_of("boss"), branch_with(world.a1, "main", ["One"])
    named = {
        one["key"]: one
        for one in boss.get("/api/v1/views/source.Commit").json()["list"]["address_filters"]
    }
    assert named["branch"] == {
        "key": "branch", "label": "Branch", "endpoint": f"{MODELS}branch/", "title": "name",
    }  # fmt: skip
    assert (named["repository"]["label"], named["repository"]["title"]) == ("Repository", "address")
    assert set(named) == {"branch", "repository"}
    assert boss.get(f"{named['branch']['endpoint']}{main.pk}").json()["name"] == "main"


def test_the_branches_of_a_repository(world: Any) -> None:  # noqa: F811
    boss, main = api_of("boss"), branch_with(world.a1, "main", ["Add VAT report"])
    shop = branch_with(world.a1, "19.0-shop", ["Shop colours"])
    choose(boss, environment(world.a1), main)
    choose(boss, environment(world.a1, "staging"), main)
    url = f"{MODELS}branch/?repository={main.repository_id}"
    rows = {row["name"]: row for row in boss.get(url).json()["results"]}
    newest = Commit.objects.get(number=main.commit)
    assert rows["main"]["newest_commit"] == [
        {"name": short(newest), "href": f"/commits/{newest.pk}"}
    ]
    assert rows["main"]["commits_route"] == commits_of(main)
    assert [one["name"] for one in rows["main"]["used_by"]] == ["A1-prod", "A1-stg"]
    assert rows["main"]["used_by"][0] == {
        "type": "environment", "id": environment(world.a1).pk, "name": "A1-prod",
        "project": world.a1.pk,
    }  # fmt: skip
    assert rows["19.0-shop"]["used_by"] == []
    Branch.objects.filter(pk=shop.pk).update(gone_since=timezone.now())
    present = boss.get(f"{url}&filter=present").json()["results"]
    assert [row["name"] for row in present] == ["main"]


def test_a_person_of_one_environment_reads_no_name_of_another(world: Any) -> None:  # noqa: F811
    boss, main = api_of("boss"), branch_with(world.a1, "main", ["One"])
    env, other = environment(world.a1), environment(world.a1, "staging")
    choose(boss, env, main)
    choose(boss, other, main)
    person = api_of("one", "developer", environment=env)
    for row in person.get(f"{MODELS}branch/").json()["results"]:
        assert [one["name"] for one in row["used_by"]] == ["A1-prod"]
    assert person.get(f"{ENVIRONMENT}{other.pk}").status_code == 404
    # What the page shows of the repository is what the repository's own rule lets this person see.
    sees = person.get(of(main.repository_id)).status_code == 200
    assert (code(person, env)["code_repository"] is not None) is sees


def test_another_client_sees_nothing_of_it(world: Any) -> None:  # noqa: F811
    main = branch_with(world.b1, "main", ["Secret"])
    env = environment(world.b1)
    choose(api_of("boss"), env, main)
    for role in ("developer", "functional_consultant"):
        person = api_of(role, role, client=world.a)
        assert person.get(f"{ENVIRONMENT}{env.pk}").status_code == 404
        for query in (f"branch={main.pk}", "group_by=author"):
            answer = person.get(f"{MODELS}commit/?{query}")
            assert answer.status_code == 200 and b"Secret" not in answer.content
            assert not (answer.json().get("results") or answer.json().get("groups"))


def test_a_force_push_takes_a_commit_off_the_list_of_its_branch(world: Any) -> None:  # noqa: F811
    boss, env = api_of("boss"), environment(world.a1)
    main = branch_with(world.a1, "main", ["New", "Pushed away"])
    dev = branch_with(world.a1, "dev", ["Else"])
    choose(boss, env, main)
    away = Commit.objects.get(title="Pushed away")
    BranchCommit.objects.create(branch=dev, commit=away)
    BranchCommit.objects.filter(branch=main, commit=away).update(gone=True)

    def titles(query: str) -> list[str]:
        rows = boss.get(f"{MODELS}commit/?{query}").json()["results"]
        return sorted(row["title"] for row in rows)

    assert titles(f"branch={main.pk}") == ["New"]
    assert titles(f"branch={dev.pk}") == ["Else", "Pushed away"]
    assert titles(f"repository={main.repository_id}") == ["Else", "New", "Pushed away"]
    assert code(boss, env)["code_commits"][0]["name"] == "All 1"


def test_commits_are_searched_filtered_and_grouped(world: Any) -> None:  # noqa: F811
    boss, main = api_of("boss"), branch_with(world.a1, "main", ["Add VAT", "Fix layout"])
    branch_with(world.a1, "dev", ["Elsewhere"])
    Commit.objects.filter(title="Fix layout").update(author="Sara")
    url = f"{MODELS}commit/?branch={main.pk}"
    assert [r["title"] for r in boss.get(f"{url}&search=vat").json()["results"]] == ["Add VAT"]
    groups = boss.get(f"{url}&group_by=author").json()["groups"]
    assert {(one["label"], one["count"]) for one in groups} == {("Ali", 1), ("Sara", 1)}
    groups = boss.get(f"{url}&group_by=committed_at:month").json()["groups"]
    assert [one["count"] for one in groups] == [2]


@pytest.mark.parametrize("model", ["branch", "commit"])
def test_a_longer_list_asks_no_more_questions(world: Any, model: str) -> None:  # noqa: F811
    boss = api_of("boss")

    def asked() -> int:
        with CaptureQueriesContext(
            connection,
        ) as queries:
            assert boss.get(f"{MODELS}{model}/").status_code == 200
        return len(queries)

    choose(boss, environment(world.a1), branch_with(world.a1, "main", ["One"]))
    asked()
    few = asked()
    for number in range(4):
        branch_with(world.a1, f"b{number}", [f"Title {number}"])
    choose(boss, environment(world.a1, "staging"), Branch.objects.get(name="b1"))
    assert asked() == few


def test_the_views_name_their_pages() -> None:
    models = declarations()
    environment_form = models["tenancy.Environment"].form
    tabs = [node.key for node in environment_form.children if type(node).__name__ == "Tab"]
    assert tabs[-3:] == ["code", "operations", "settings"]
    repository = models["source.Repository"].form
    assert [n.key for n in repository.children if type(n).__name__ == "Tab"] == ["branches"]
    assert (models["source.Commit"].route, models["source.Branch"].route) == (
        "/commits", "/branches",
    )  # fmt: skip
