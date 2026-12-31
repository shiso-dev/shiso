"""A fetch that hits a limit says the value in force and what to do (user review of the settings
pages)."""

from typing import Any

import pytest

from base.tests.authority_helpers import world  # noqa: F401
from source import placement
from source.tests import test_verify_operation
from source.tests.checking_helpers import git, working  # noqa: F401
from source.tests.repository_helpers import api_of, names  # noqa: F401
from source.tests.test_fetch_operation import started, work
from source.tests.test_limits import _roles, branches, look, setting  # noqa: F401

pytestmark = pytest.mark.django_db

SIZE = "Maximum repository size (GB)"
TOO_MANY = (
    "The maximum is 10 branches. Delete branches at the Git host, or ask an administrator to "
    "raise Maximum branches in a repository in Settings."
)


def test_a_server_fetch_says_the_size_it_had_and_the_setting():
    args = {"repositories": [], "gigabytes": 7, "minutes": 30}
    assert placement.reason({"error": "size"}, args) == (
        "The repository of this project is larger than 7 GB. Make it smaller, or ask an "
        f"administrator to raise {SIZE} in Settings."
    )
    assert placement.reason({"error": "time"}, args) == (
        "The fetch took longer than 30 minutes. Make the repository smaller, or ask an "
        "administrator to raise Fetch timeout (minutes) in Settings."
    )


def test_at_the_most_a_server_takes_no_higher_setting_is_advised():
    said = placement.reason({"error": "time"}, {"minutes": placement.LONGEST_MINUTES})
    assert "115 minutes" in said and "raise" not in said


@pytest.mark.parametrize(
    ("state", "said"),
    [
        ("branches", TOO_MANY),
        (
            "size",
            "The maximum is 5 GB. Make the repository smaller, or ask an administrator to raise "
            f"{SIZE} in Settings.",
        ),
    ],
)
def test_the_repository_page_says_it_as_its_next_step(world: Any, git: Any, state: str, said: str):  # noqa: F811
    setting("source.most_branches", 10)
    repository = working(world.a1)
    repository.__class__.objects.filter(pk=repository.pk).update(state=state)
    shown = api_of("reader", "developer", project=repository.project).get(
        f"/api/v1/models/source.repository/{repository.pk}"
    )
    assert shown.json()["next_step"] == said


def test_a_fetch_now_that_hits_a_limit_fails_with_the_sentence(world: Any, git: Any):  # noqa: F811
    setting("source.most_branches", 10)
    operation = started(working(world.a1))
    git.branches = branches(11)
    assert work(operation) == {"outcome": "failed", "reason": f"Too many branches. {TOO_MANY}"}


def test_a_verify_that_finds_too_many_branches_says_it(world: Any, git: Any):  # noqa: F811
    setting("source.most_branches", 10)
    operation = test_verify_operation.started(working(world.a1))
    git.branches = branches(11)
    assert test_verify_operation.work(operation)["outcome"] == "succeeded"
    operation.refresh_from_db()
    assert operation.result == {"status": f"Too many branches. {TOO_MANY}"}
