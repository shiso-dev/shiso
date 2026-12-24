"""The copy of a repository in the Git service goes when the repository does, also when the service
does not answer at that moment."""

from types import SimpleNamespace
from typing import Any, cast

import pytest
from django.db import transaction
from temporalio.client import ScheduleActionStartWorkflow

from base.runner import worker
from base.runner.runs import last_success
from base.tests.authority_helpers import world  # noqa: F401
from base.tests.m02_world import ensure_roles
from source import git_client, services
from source.git_client import GitServiceError
from source.models import ForgottenCopy, Repository
from source.schedules import MINUTE
from source.tests.repository_helpers import add, api_of, names, of  # noqa: F401

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _roles(names: Any) -> None:  # noqa: F811
    ensure_roles()


@pytest.fixture
def forgotten(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """What the service was asked to forget, and for which repositories it fails, and how."""
    state = SimpleNamespace(asked=[], fails={})

    def forget(service: str, repository: int, seconds: int) -> None:
        state.asked.append(repository)
        if repository in state.fails:
            raise GitServiceError(state.fails[repository])

    monkeypatch.setattr(git_client, "forget", forget)
    return state


def waiting() -> set[int]:
    return set(ForgottenCopy.objects.values_list("repository", flat=True))


def test_deleting_a_repository_forgets_its_copy(world: Any, forgotten: Any) -> None:  # noqa: F811
    boss = api_of("boss")
    kept, gone = (add(boss, project).json()["id"] for project in (world.a1, world.b1))
    assert boss.delete(of(gone)).status_code == 204
    assert not forgotten.asked  # the web process never talks to the Git service
    assert services.forget_copies() == 0
    assert forgotten.asked == [gone] and Repository.objects.filter(pk=kept).exists()
    assert not waiting()


def test_a_copy_that_could_not_be_removed_is_tried_again(world: Any, forgotten: Any) -> None:  # noqa: F811
    boss = api_of("boss")
    first, second = (add(boss, project).json()["id"] for project in (world.a1, world.b1))
    for pk in (first, second):
        boss.delete(of(pk))
    forgotten.fails[first] = "busy"
    assert services.forget_copies() == 1  # one that fails does not hold up the others
    assert waiting() == {first} and second in forgotten.asked
    forgotten.fails.clear()
    assert services.forget_copies() == 0 and not waiting()


def test_a_service_that_does_not_answer_is_asked_once(world: Any, forgotten: Any) -> None:  # noqa: F811
    """Each question may take a minute, and the next run comes in one."""
    boss = api_of("boss")
    both = {add(boss, project).json()["id"] for project in (world.a1, world.b1)}
    for pk in both:
        boss.delete(of(pk))
        forgotten.fails[pk] = "service"
    assert services.forget_copies() == 2 and waiting() == both
    assert len(forgotten.asked) == 1


def test_a_number_that_never_had_a_copy_is_done_with(forgotten: Any) -> None:
    ForgottenCopy.objects.create(repository=99_999)
    forgotten.fails[99_999] = "number"
    assert services.forget_copies() == 0


def test_a_deletion_that_is_rolled_back_forgets_nothing(world: Any, forgotten: Any) -> None:  # noqa: F811
    pk = add(api_of("boss"), world.a1).json()["id"]
    with pytest.raises(RuntimeError), transaction.atomic():
        services.remove(None, Repository.objects.get(pk=pk))
        raise RuntimeError
    assert Repository.objects.filter(pk=pk).exists() and not waiting()


def test_every_minute_the_worker_forgets(world: Any, forgotten: Any) -> None:  # noqa: F811
    from source.jobs import forget_copies as run

    schedule = worker.build_schedule(MINUTE)
    assert schedule.spec.intervals[0].every.total_seconds() == 60
    assert isinstance(schedule.action, ScheduleActionStartWorkflow)
    assert schedule.action.workflow in {one.__name__ for one in worker.WORKFLOWS}
    cast(Any, run).__wrapped__()  # without the closing of connections
    assert last_success(MINUTE.id)
