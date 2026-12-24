"""Which branch an environment takes its code from, and who sees branches and commits."""

from typing import Any

import pytest
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from base.tenancy.models import Environment
from base.tests.authority_helpers import world  # noqa: F401
from base.tests.m02_world import ensure_roles
from source.models import Branch, BranchCommit, Commit, EnvironmentBranch, Repository
from source.tests.repository_helpers import api_of, confirmed, names, of  # noqa: F401

pytestmark = pytest.mark.django_db
MODELS = "/api/v1/models/source."
CHOSEN = f"{MODELS}environmentbranch/"


@pytest.fixture(autouse=True)
def _roles(names: Any) -> None:  # noqa: F811
    ensure_roles()


def branch_of(project: Any, name: str = "main", **fields: Any) -> Branch:
    use = fields.get("use", "main")
    repository = Repository.objects.filter(project=project, use=use).first()
    address = f"git@git.example.com:acme/{use}.git"
    repository = repository or confirmed(project, address=address, use=use)
    branch = Branch.objects.create(repository=repository, name=name, commit="a" * 40)
    commit = Commit.objects.create(
        repository=repository, number=f"{branch.pk:040x}", title=f"Secret of {project.name}",
        author="A", committed_at=timezone.now(),
    )  # fmt: skip
    BranchCommit.objects.create(branch=branch, commit=commit)
    return branch


def environment(project: Any, kind: str = "production") -> Environment:
    return Environment.objects.filter(project=project, kind=kind).get()


def choose(api: Any, env: Environment, branch: Branch) -> Any:
    return api.post(CHOSEN, {"environment": env.pk, "branch": branch.pk}, format="json")


def test_an_environment_takes_a_branch_of_its_own_main_repository(world: Any) -> None:  # noqa: F811
    boss, branch = api_of("boss"), branch_of(world.a1)
    made = choose(boss, environment(world.a1), branch)
    assert made.status_code == 201, made.content
    assert made.json()["branch_name"] == "main"
    assert choose(boss, environment(world.a1, "staging"), branch).status_code == 201  # two share
    again = choose(boss, environment(world.a1), branch)
    assert again.status_code == 400 and "environment" in again.json()
    other = branch_of(world.a1, "dev")
    url = f"{CHOSEN}{made.json()['id']}"
    assert boss.patch(url, {"branch": other.pk}, format="json").status_code == 200
    assert boss.patch(url, {"branch": branch_of(world.b1).pk}, format="json").status_code == 400
    moved = boss.patch(url, {"environment": environment(world.b1).pk}, format="json")
    assert moved.status_code == 400
    assert EnvironmentBranch.objects.get(pk=made.json()["id"]).branch == other
    assert boss.delete(url).status_code == 204


def test_no_branch_of_another_project_or_of_a_submodule(world: Any) -> None:  # noqa: F811
    boss, env = api_of("boss"), environment(world.a1)
    of_other, of_submodule = branch_of(world.b1), branch_of(world.a1, use="submodule")
    for branch in (of_other, of_submodule):
        answer = choose(boss, env, branch)
        assert answer.status_code == 400 and "branch" in answer.json(), answer.content
    assert not EnvironmentBranch.objects.exists()


def test_the_database_refuses_it_too(world: Any) -> None:  # noqa: F811
    env, mine = environment(world.a1), branch_of(world.a1)
    theirs, sub = branch_of(world.b1), branch_of(world.a1, use="submodule")
    right = {"environment_id": env.pk, "branch_id": mine.pk, "project_id": world.a1.pk,
             "repository_id": mine.repository_id, "use": "main"}  # fmt: skip
    wrong = [
        {"branch_id": theirs.pk},
        {"branch_id": theirs.pk, "repository_id": theirs.repository_id},
        {"branch_id": theirs.pk, "repository_id": theirs.repository_id, "project_id": world.b1.pk},
        {"branch_id": sub.pk, "repository_id": sub.repository_id},
        {"branch_id": sub.pk, "repository_id": sub.repository_id, "use": "submodule"},
    ]
    for change in wrong:
        with pytest.raises(IntegrityError), transaction.atomic():
            EnvironmentBranch.objects.bulk_create([EnvironmentBranch(**right | change)])
            check_now()
    EnvironmentBranch.objects.bulk_create([EnvironmentBranch(**right)])
    check_now()
    for rows, change in (
        (Repository.objects.filter(pk=mine.repository_id), {"use": "submodule"}),
        (Repository.objects.filter(pk=mine.repository_id), {"project": world.b1}),
        (Branch.objects.filter(pk=mine.pk), {"repository": theirs.repository_id}),
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            rows.update(**change)
            check_now()


def check_now() -> None:
    from django.db import connection

    connection.check_constraints()


def test_a_repository_in_use_keeps_its_place_with_a_reason(world: Any) -> None:  # noqa: F811
    boss, branch = api_of("boss"), branch_of(world.a1)
    made = choose(boss, environment(world.a1), branch).json()
    url = of(branch.repository_id)
    refused = boss.delete(url)
    assert refused.status_code == 409 and "takes its code" in refused.content.decode()
    refused = boss.patch(url, {"use": "submodule"}, format="json")
    assert refused.status_code == 400 and "takes its code" in refused.content.decode()
    boss.delete(f"{CHOSEN}{made['id']}")
    assert boss.delete(url).status_code == 204
    assert not Branch.objects.exists() and not Commit.objects.exists()


def test_an_environment_can_be_deleted_with_its_choice(world: Any) -> None:  # noqa: F811
    boss, env = api_of("boss"), environment(world.a1)
    choose(boss, env, branch_of(world.a1))
    assert boss.delete(f"/api/v1/models/tenancy.environment/{env.pk}").status_code == 204
    assert not EnvironmentBranch.objects.exists()


def test_another_clients_branches_and_commits_do_not_exist(world: Any) -> None:  # noqa: F811
    mine, theirs = branch_of(world.a1), branch_of(world.b1, "only-b1")
    boss = api_of("boss")
    choose(boss, environment(world.b1), theirs)
    reader = api_of("reader", "developer", project=world.a1)
    hidden = {
        "branch": theirs.pk,
        "commit": theirs.commits.get().pk,
        "environmentbranch": EnvironmentBranch.objects.get().pk,
    }
    for model, pk in hidden.items():
        assert boss.get(f"{MODELS}{model}/{pk}").status_code == 200
        assert reader.get(f"{MODELS}{model}/{pk}").status_code == 404
        listed = reader.get(f"{MODELS}{model}/")
        assert listed.status_code == 200 and "Secret of B1" not in listed.content.decode()
        assert pk not in [row["id"] for row in listed.json()["results"]]
    for model, own, other in (
        ("source.Branch", "main", "only-b1"),
        ("source.Commit", "Secret of A1", "Secret of B1"),
    ):
        everything, seen = (exported(api, model) for api in (boss, reader))
        assert own in everything and other in everything  # so the export does carry the text
        assert own in seen and other not in seen
    # The choice of a branch has no list, so nobody can export it.
    assert boss.get("/api/v1/exports/source.EnvironmentBranch").status_code == 404
    for query in (f"branch={theirs.pk}", f"repository={theirs.repository_id}"):
        assert reader.get(f"{MODELS}commit/?{query}").json()["results"] == []
    found = reader.get(f"{MODELS}commit/?branch={mine.pk}").json()["results"]
    assert [row["title"] for row in found] == ["Secret of A1"]
    assert choose(reader, environment(world.a1), theirs).status_code == 400
    assert choose(reader, environment(world.b1), theirs).status_code in (400, 403, 404)


def exported(api: Any, model: str) -> str:
    answer = api.get(f"/api/v1/exports/{model}")
    assert answer.status_code == 200, model
    return b"".join(answer).decode()


def test_the_commits_do_not_tell_the_branch_of_a_hidden_environment(world: Any) -> None:  # noqa: F811
    boss = api_of("boss")
    branch_of(world.a1)
    dev, hidden = branch_of(world.a1, "dev"), environment(world.a1)
    choose(boss, hidden, dev)
    person = api_of("one", "developer", environment=environment(world.a1, "staging"))
    assert person.get(CHOSEN).json()["results"] == []
    every = [row["id"] for row in person.get(f"{MODELS}commit/").json()["results"]]
    asked = person.get(f"{MODELS}commit/?environment={hidden.pk}").json()["results"]
    assert len(every) == 2 and [row["id"] for row in asked] == every


def test_only_manage_source_chooses_and_nobody_writes_what_the_host_says(world: Any) -> None:  # noqa: F811
    branch, env = branch_of(world.a1), environment(world.a1)
    viewer = api_of("viewer", "functional_consultant", client=world.a)
    assert choose(viewer, env, branch).status_code == 403
    assert not EnvironmentBranch.objects.exists()
    boss = api_of("boss")
    for model, row in (("branch", branch), ("commit", branch.commits.get())):
        url = f"{MODELS}{model}/{row.pk}"
        assert boss.patch(url, {"name": "x", "title": "x"}, format="json").status_code == 405
        assert boss.delete(url).status_code == 405
        assert boss.post(f"{MODELS}{model}/", {}, format="json").status_code == 405


def test_a_commit_on_very_many_branches_names_the_first_ones(world: Any) -> None:  # noqa: F811
    """A page of commits must not load every branch of each."""
    branch = branch_of(world.a1)
    commit = Commit.objects.get(branches=branch)
    more = Branch.objects.bulk_create(
        Branch(repository=branch.repository, name=f"b{n:02}", commit="a" * 40) for n in range(30)
    )
    links = [BranchCommit(branch=one, commit=commit) for one in more]
    BranchCommit.objects.bulk_create(links[:19])
    boss, url = api_of("boss"), f"{MODELS}commit/"
    shown = [*(f"b{n:02}" for n in range(19)), "main"]
    assert boss.get(url).json()["results"][0]["branch_names"] == shown  # all twenty
    BranchCommit.objects.bulk_create(links[19:])
    with CaptureQueriesContext(connection) as asked:
        found = boss.get(url).json()["results"][0]["branch_names"]
    assert found == [*(f"b{n:02}" for n in range(20)), "and more"]
    (query,) = [one["sql"] for one in asked if '"source_branchcommit"."id"' in one["sql"]]
    assert "ROW_NUMBER" in query
