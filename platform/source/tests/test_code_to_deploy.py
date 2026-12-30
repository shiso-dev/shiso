"""The row "To deploy" on the tab Code of an environment. SHISO knows no running commit until it has
deployed, so every module of the newest commit is to deploy, or SHISO says why it cannot say."""

from typing import Any

import pytest

from base.tests.authority_helpers import world  # noqa: F401
from source.models import Commit, CommitModule
from source.tests.repository_helpers import api_of, names  # noqa: F401
from source.tests.test_environment_branch import _roles, branch_of, choose, environment  # noqa: F401

pytestmark = pytest.mark.django_db
ENVIRONMENTS = "/api/v1/models/tenancy.environment/"


def prepared(world: Any, state: str, modules: int = 0) -> tuple[Any, Commit]:  # noqa: F811
    env, branch = environment(world.a1), branch_of(world.a1)
    assert choose(api_of("boss"), env, branch).status_code == 201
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


def row(env: Any) -> Any:
    answer = api_of("boss").get(f"{ENVIRONMENTS}{env.pk}")
    assert answer.status_code == 200, answer.content
    return answer.json()["code_to_deploy"]


@pytest.mark.parametrize(
    "modules,words", [(3, "All 3 modules"), (1, "1 module"), (0, "No modules")]
)
def test_every_module_of_the_newest_commit(world: Any, modules: int, words: str) -> None:  # noqa: F811
    env, commit = prepared(world, "ready", modules)
    if not modules:
        CommitModule.objects.filter(commit=commit).delete()
    assert row(env) == [{"name": words, "href": f"/commits/{commit.pk}"}]


@pytest.mark.parametrize(
    "state,words",
    [
        ("unread", "Not read yet"),
        ("reading", "Not read yet"),
        ("problems", "Cannot say: the commit has problems"),
        ("waiting", "Cannot say: waiting for a submodule"),
    ],
)
def test_what_shiso_cannot_say(world: Any, state: str, words: str) -> None:  # noqa: F811
    env, commit = prepared(world, state)
    assert row(env) == [{"name": words, "href": f"/commits/{commit.pk}"}]


def test_a_branch_whose_newest_commit_is_not_here(world: Any) -> None:  # noqa: F811
    env, commit = prepared(world, "ready")
    commit.delete()
    assert row(env) == [{"name": "Not read yet", "href": f"/repositories/{commit.repository_id}"}]


def test_no_branch_no_row_and_nobody_else_sees_it(world: Any) -> None:  # noqa: F811
    assert row(environment(world.a1)) is None
    env, _ = prepared(world, "ready", 1)
    other = api_of("other", "developer", client=world.b)
    assert other.get(f"{ENVIRONMENTS}{env.pk}").status_code == 404
