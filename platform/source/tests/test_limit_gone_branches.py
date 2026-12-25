"""A host that changes its names at every look: the branches that are gone do not pile up."""

from typing import Any

import pytest
from django.utils import timezone

from base.tenancy.models import Environment
from base.tests.authority_helpers import world  # noqa: F401
from source import checking
from source.models import Branch, Commit, EnvironmentBranch
from source.tests.checking_helpers import git, working  # noqa: F401
from source.tests.repository_helpers import names  # noqa: F401
from source.tests.test_limits import _roles, look, setting  # noqa: F401

pytestmark = pytest.mark.django_db


def test_names_that_change_at_every_look_do_not_pile_up(world: Any, git: Any) -> None:  # noqa: F811
    setting("source.most_branches", 10)
    git.branches = {"main": ["one"], "used": ["two", "one"]}
    repository = look(working(world.a1))
    environment = Environment.objects.filter(project=world.a1)[0]
    used = Branch.objects.get(repository=repository, name="used")
    EnvironmentBranch.objects.create(environment=environment, branch=used)
    for n in range(4):
        names_ = [f"n{n}-{m}" for m in range(9)]
        git.branches = {"main": ["one"], **{name: [f"c-{name}", "one"] for name in names_}}
        look(repository)
    gone = Branch.objects.filter(repository=repository, gone_since__isnull=False)
    assert gone.exclude(pk=used.pk).count() == 10 and gone.filter(pk=used.pk).exists()
    assert gone.filter(name__startswith="n2-").count() == 9  # the latest stay
    checking.prune_commits()
    assert not Commit.objects.filter(branchcommit=None).exists()


def test_a_look_leaves_no_commit_that_no_branch_shows(world: Any, git: Any) -> None:  # noqa: F811
    setting("source.most_branches", 10)
    git.branches = {"main": ["other"]}
    other = look(working(world.b1))
    loose = Commit.objects.create(
        repository=other, number="f" * 40, title="", author="", committed_at=timezone.now()
    )
    git.branches = {"main": ["one"]}
    repository = look(working(world.a1))
    for n in range(3):  # each look drops the names, and with them the commits, of the one before
        git.branches = {"main": ["one"], **{f"n{n}-{m}": [f"c{n}-{m}", "one"] for m in range(9)}}
        look(repository)
    commits = Commit.objects.filter(repository=repository)
    assert commits.exists() and not commits.filter(branchcommit=None).exists()
    assert Commit.objects.filter(pk=loose.pk).exists()  # another repository's wait for the prune
