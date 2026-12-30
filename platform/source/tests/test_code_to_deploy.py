"""The row "To deploy" on the tab Code of an environment. SHISO knows no running commit until it has
deployed, so every module of the newest commit is to deploy, or SHISO says why it cannot say."""

from typing import Any

import pytest

from base.tests.authority_helpers import world  # noqa: F401
from source.models import Commit, CommitModule
from source.tests.repository_helpers import api_of, names, of  # noqa: F401
from source.tests.test_environment_branch import _roles, branch_of, choose, environment  # noqa: F401

pytestmark = pytest.mark.django_db
ENVIRONMENTS = "/api/v1/models/tenancy.environment/"
NOT_READ = "Known once SHISO has read it"


@pytest.fixture
def boss(_roles: None) -> Any:  # noqa: F811
    return api_of("boss")


def prepared(boss: Any, world: Any, state: str, modules: int = 0) -> tuple[Any, Commit]:  # noqa: F811
    env, branch = environment(world.a1), branch_of(world.a1)
    assert choose(boss, env, branch).status_code == 201
    commit = Commit.objects.get(repository=branch.repository)
    branch.commit = commit.number
    branch.save()
    Commit.objects.filter(pk=commit.pk).update(state=state)
    branch.repository.state = "works"
    branch.repository.save()
    for n in range(modules):
        CommitModule.objects.create(
            commit=commit, folder=f"m{n}", name=f"m{n}", position=n, manifest="__manifest__.py"
        )
    CommitModule.objects.create(
        commit=commit, folder="x/m0", name="m0", position=99, hidden=True,
        manifest="__manifest__.py",
    )  # fmt: skip
    return env, commit


def row(boss: Any, env: Any) -> Any:
    answer = boss.get(f"{ENVIRONMENTS}{env.pk}")
    assert answer.status_code == 200, answer.content
    return answer.json()["code_to_deploy"]


@pytest.mark.parametrize(
    "modules,words", [(3, "All 3 modules"), (1, "1 module"), (0, "No modules")]
)
def test_every_module_of_the_newest_commit(
    boss: Any,
    world: Any,  # noqa: F811
    modules: int,
    words: str,
) -> None:
    env, commit = prepared(boss, world, "ready", modules)
    if not modules:
        CommitModule.objects.filter(commit=commit).delete()
    assert row(boss, env) == [{"name": words, "href": f"/commits/{commit.pk}"}]


@pytest.mark.parametrize(
    "state,words",
    [
        ("unread", NOT_READ),
        ("reading", NOT_READ),
        ("problems", "This commit cannot be deployed"),
        ("waiting", "Known once the submodule is there"),
    ],
)
def test_what_shiso_cannot_say(boss: Any, world: Any, state: str, words: str) -> None:  # noqa: F811
    env, commit = prepared(boss, world, state)
    assert row(boss, env) == [{"name": words, "href": f"/commits/{commit.pk}"}]


def test_a_branch_whose_newest_commit_is_not_here(boss: Any, world: Any) -> None:  # noqa: F811
    env, commit = prepared(boss, world, "ready")
    commit.delete()
    assert row(boss, env) == [{"name": NOT_READ, "href": f"/repositories/{commit.repository_id}"}]


def test_no_branch_no_row_and_nobody_else_sees_it(boss: Any, world: Any) -> None:  # noqa: F811
    assert row(boss, environment(world.a1)) is None
    env, _ = prepared(boss, world, "ready", 1)
    other = api_of("other", "developer", client=world.b)
    assert other.get(f"{ENVIRONMENTS}{env.pk}").status_code == 404


def test_whoever_does_not_see_the_repository_has_no_row(boss: Any, world: Any) -> None:  # noqa: F811
    env, commit = prepared(boss, world, "ready", 2)
    person = api_of("one", "developer", environment=env)
    sees = person.get(of(commit.repository_id)).status_code == 200
    assert (row(person, env) is not None) is sees
