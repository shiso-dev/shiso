""" "Verify" from the web: an ordinary operation on the project, which the worker runs. Who may
start one, for which repository, what its row holds, and how it ends."""

import json
from typing import Any
from uuid import uuid4

import pytest
from temporalio.exceptions import ApplicationError

from base.accounts.authority import AuthorityContext
from base.tests.authority_helpers import api_as, grant, make_user, world  # noqa: F401
from base.tests.m02_world import ensure_roles
from fleet.operations import services as operations
from fleet.operations.models import Operation, OutboxEvent
from source import services
from source.models import Repository
from source.operations import repositories_of
from source.tests.repository_helpers import (  # noqa: F401
    LIST,
    OPERATIONS,
    SSH,
    api_of,
    ask_to_verify,
    confirmed,
    host,
    names,
    of,
)

pytestmark = pytest.mark.django_db
VERIFY = "source.repository.verify"
S = Operation.State


@pytest.fixture(autouse=True)
def _roles(host: Any) -> None:  # noqa: F811
    ensure_roles()


def verify(api: Any, repository: Repository) -> Any:
    return api.post(of(repository.pk, "verify"), {}, format="json")


def ask(api: Any, projects: list[int], arguments: Any) -> Any:
    return ask_to_verify(api, projects, arguments, uuid4().hex)


def started(repository: Repository) -> Operation:
    answer = verify(api_of("starter", "developer", project=repository.project), repository)
    assert answer.status_code == 200, answer.content
    return Operation.objects.get(action_type=VERIFY)


def work(operation: Operation) -> Any:
    from source.jobs import verify_repository

    run: Any = verify_repository
    return run.__wrapped__(str(operation.pk))  # without the closing of connections


def test_verify_is_an_operation_on_the_project(world: Any) -> None:  # noqa: F811
    """A1 holds production: a developer it is assigned to verifies there all the same."""
    repository = confirmed(world.a1)
    operation = started(repository)
    assert operation.state == S.QUEUED  # reads only, so nobody has to approve it
    assert operation.targets == [{"type": "project", "id": world.a1.pk}]
    plan = operations.latest_revision(operation).content
    assert plan["arguments"] == {"repository": repository.pk}
    assert SSH not in json.dumps(plan) and "ssh-" not in json.dumps(plan)
    event = OutboxEvent.objects.get(operation=operation)
    assert event.payload["workflow_type"] == "SourceVerifyWorkflow"


def test_the_operation_names_its_repository_and_says_what_came_out(  # noqa: F811
    world: Any,  # noqa: F811
    host: Any,  # noqa: F811
) -> None:
    boss = api_of("boss")
    first = confirmed(world.a1)
    second = Repository(
        project=world.a1, address="https://git.example.com/oca/web", use="submodule"
    )
    services.add(None, second)
    host.fails = "key_refused"
    for repository in (first, second):
        assert verify(boss, repository).status_code == 200
    # The project's own reader, who may not read logs in full.
    reader = api_of("reader", "functional_consultant", project=world.a1)
    rows = reader.get(OPERATIONS).json()["results"]
    titles = {f"Verify repository {path} on {world.a1.name}" for path in ("acme/x", "oca/web")}
    assert {row["title"] for row in rows} == titles
    (of_first,) = (row["id"] for row in rows if "acme/x" in row["title"])
    assert reader.get(f"{OPERATIONS}{of_first}").json()["repository_status"] is None
    assert work(Operation.objects.get(pk=of_first))["outcome"] == "succeeded"
    shown = reader.get(f"{OPERATIONS}{of_first}")
    assert shown.json()["repository_status"] == "Key refused; add it at the Git host"
    assert "result" not in shown.json() and "git@" not in shown.content.decode()
    # A deleted repository has no name any more; its number may come back in another project.
    Repository.objects.filter(pk=first.pk).update(project=world.b1)
    title = reader.get(f"{OPERATIONS}{of_first}").json()["title"]
    assert title == f"Verify repository on {world.a1.name}"


def test_an_operation_names_a_repository_only_to_who_sees_its_project(world: Any) -> None:  # noqa: F811
    operation = started(confirmed(world.a1))
    seen = make_user("seen"), make_user("elsewhere")
    for user, project in zip(seen, (world.a1, world.b1), strict=True):
        grant(user, "developer", project=project)
    reads, other = (repositories_of([operation], AuthorityContext.for_user(user)) for user in seen)
    assert [one.path for one in reads.values()] == ["acme/x"]
    assert other == {}
    assert api_as(seen[1]).get(f"{OPERATIONS}{operation.pk}").status_code == 404


def test_one_check_of_a_repository_at_a_time(world: Any) -> None:  # noqa: F811
    boss = api_of("boss")
    first = confirmed(world.a1)
    second = confirmed(world.a2)
    assert boss.get(of(first.pk)).json()["verifying"] is False
    assert verify(boss, first).status_code == 200
    shown = boss.get(of(first.pk)).json()
    assert shown["verifying"] is True
    assert shown["actions"]["verify"]["allowed"] is False
    assert verify(boss, first).status_code == 409
    rows = {row["id"]: row for row in boss.get(LIST).json()["results"]}
    assert [rows[first.pk]["verifying"], rows[second.pk]["verifying"]] == [True, False]
    assert verify(boss, second).status_code == 200
    # Lost, failed or done: the next one may start.
    for state in (S.NEEDS_ATTENTION, S.FAILED, S.SUCCEEDED, S.CANCELED):
        Operation.objects.filter(action_type=VERIFY).update(state=state)
        assert boss.get(of(first.pk)).json()["actions"]["verify"]["allowed"] is True


def test_the_general_way_starts_one_at_a_time_too(world: Any) -> None:  # noqa: F811
    repository = confirmed(world.a1)
    dev = api_of("dev", "developer", project=world.a1)
    this = ([world.a1.pk], {"repository": repository.pk})
    first = ask_to_verify(dev, *this, "one")
    assert first.status_code == 202
    assert ask(dev, *this).status_code == 409
    assert verify(dev, repository).status_code == 409
    again = ask_to_verify(dev, *this, "one")  # the same request once more: the first answer
    assert (again.status_code, again.json()["id"]) == (202, first.json()["id"])
    assert Operation.objects.count() == 1
    Operation.objects.update(state=S.SUCCEEDED)
    assert ask(dev, *this).status_code == 202


def test_another_repository_of_the_same_project_is_free(world: Any) -> None:  # noqa: F811
    boss = api_of("boss")
    first = confirmed(world.a1)
    second = Repository.objects.create(
        project=world.a1,
        address="https://git.example.com/oca/y",
        host="h",
        path="p",
        use="submodule",
    )
    assert verify(boss, first).status_code == 200
    assert boss.get(of(second.pk)).json()["verifying"] is False
    assert verify(boss, second).status_code == 200


def several(project: Any, count: int) -> list[Repository]:
    return [
        Repository.objects.create(
            project=project, address=f"https://git.example.com/oca/{n}", host="h", path=f"p{n}",
            use="submodule",
        )
        for n in range(project.repositories.count(), project.repositories.count() + count)
    ]  # fmt: skip


@pytest.mark.parametrize("button", [True, False])
def test_a_project_has_three_open_checks_at_most(world: Any, button: bool) -> None:  # noqa: F811
    """Also when the repositories of the open ones are gone: a new one brings no free place."""
    dev = api_of("dev", "developer", project=world.a1)
    rows = several(world.a1, 5)

    def start(repository: Repository) -> Any:
        if button:
            return verify(dev, repository)
        return ask(dev, [world.a1.pk], {"repository": repository.pk})

    started = [start(row).status_code for row in rows[:3]]
    assert started == [200 if button else 202] * 3
    fourth = start(rows[3])
    assert fourth.status_code == 409
    assert "3 checks" in fourth.content.decode() and "try again" in fourth.content.decode()
    rows[0].delete()
    assert start(rows[3]).status_code == 409
    assert Operation.objects.count() == 3
    assert verify(api_of("boss"), several(world.b1, 1)[0]).status_code == 200  # another project
    ended = Operation.objects.filter(action_type=VERIFY).earliest("created_at")
    Operation.objects.filter(pk=ended.pk).update(state=S.FAILED)
    assert start(rows[3]).status_code == started[0]
    assert start(rows[4]).status_code == 409


@pytest.mark.parametrize("button", [True, False])
def test_all_checks_together_leave_half_of_the_worker_free(  # noqa: F811
    world: Any,  # noqa: F811
    settings: Any,
    button: bool,
) -> None:
    """Whoever has many projects must not take the places in which everything else runs."""
    settings.SHISO_WORKER_ACTIVITY_SLOTS = 9
    boss, places = api_of("boss"), [world.a1, world.a1, world.a2, world.b1]
    for project in places:
        assert verify(boss, several(project, 1)[0]).status_code == 200
    rows = several(world.a2, 1)

    def start() -> Any:
        if button:
            return verify(boss, rows[0])
        return ask(boss, [world.a2.pk], {"repository": rows[0].pk})

    refused = start()
    assert refused.status_code == 409 and "for all projects" in refused.content.decode()
    assert Operation.objects.count() == 4
    ended = Operation.objects.earliest("created_at")
    Operation.objects.filter(pk=ended.pk).update(state=S.FAILED)
    assert start().status_code == (200 if button else 202)


def test_only_manage_source_on_that_project_starts_one(world: Any) -> None:  # noqa: F811
    repository, theirs = confirmed(world.a2), confirmed(world.b1)
    both = make_user("both")
    grant(both, "developer", project=world.a1)
    grant(both, "operations", project=world.a2)
    api = api_as(both)
    assert api.get(of(repository.pk)).status_code == 200
    assert verify(api, repository).status_code == 403
    assert ask(api, [world.a2.pk], {"repository": repository.pk}).status_code == 403
    assert verify(api, theirs).status_code == 404
    assert ask(api, [world.b1.pk], {"repository": theirs.pk}).status_code == 400
    assert not Operation.objects.exists()


def test_the_repository_has_to_belong_to_the_target(world: Any) -> None:  # noqa: F811
    """And the answer is the same for one that does not exist, so nobody can count them."""
    mine, theirs = confirmed(world.a1), confirmed(world.b1)
    dev = api_of("dev", "developer", project=world.a1)
    other = ask(dev, [world.a1.pk], {"repository": theirs.pk})
    missing = ask(dev, [world.a1.pk], {"repository": 999_999_999})
    assert other.status_code == missing.status_code == 400
    assert other.json() == missing.json()
    assert not Operation.objects.exists()
    assert ask(dev, [world.a1.pk], {"repository": mine.pk}).status_code == 202  # the control


def test_nothing_but_a_repositorys_number_is_taken(world: Any) -> None:  # noqa: F811
    """Of a repository that exists: otherwise "no such repository" would refuse each of them."""
    pk = confirmed(world.a1).pk
    boss = api_of("boss")
    for arguments in (
        {},
        {"repository": str(pk)},
        {"repository": True},
        {"repository": 0},
        {"repository": 2**63},
        {"repository": pk, "address": "git@evil.example.com:x.git"},
    ):
        assert ask(boss, [world.a1.pk], arguments).status_code == 400, arguments
    assert not Operation.objects.exists()
    assert ask(boss, [world.a1.pk], {"repository": pk}).status_code == 202  # the control


def test_one_project_for_each_check(world: Any) -> None:  # noqa: F811
    repository = confirmed(world.a1)
    both = [world.a1.pk, world.a2.pk]
    assert ask(api_of("boss"), both, {"repository": repository.pk}).status_code == 400


def test_a_key_that_can_write_is_not_asked_about_again(world: Any) -> None:  # noqa: F811
    repository = confirmed(world.a1)
    Repository.objects.update(state="key_writes")
    assert verify(api_of("boss"), repository).status_code == 409
    assert not Operation.objects.exists()


def test_the_worker_writes_down_what_came_out(world: Any, host: Any) -> None:  # noqa: F811
    repository = confirmed(world.a1)
    operation = started(repository)
    host.fails = "key_refused"
    assert work(operation) == {"outcome": "succeeded", "reason": ""}  # the check itself worked
    operation.refresh_from_db()
    repository.refresh_from_db()
    assert (operation.state, repository.state) == (S.RUNNING, "key_refused")
    assert operation.result == {"status": Repository.STATES["key_refused"][2]}
    host.fails = ""
    assert work(operation)["outcome"] == "succeeded"  # again after a lost answer: asks again
    repository.refresh_from_db()
    assert repository.state == "works"


def test_a_check_that_could_not_ask_has_failed(world: Any, host: Any) -> None:  # noqa: F811
    operation = started(confirmed(world.a1))
    host.fails = "service"
    done = work(operation)
    assert done == {"outcome": "failed", "reason": Repository.STATES["service"][2]}


@pytest.mark.parametrize("gone", [False, True])
def test_a_check_whose_answer_does_not_count_has_failed(  # noqa: F811
    world: Any,  # noqa: F811
    host: Any,  # noqa: F811
    gone: bool,
) -> None:
    """The repository was changed or deleted while the host was asked."""
    repository = confirmed(world.a1)
    operation = started(repository)
    row = Repository.objects.filter(pk=repository.pk)
    host.during = row.delete if gone else lambda: row.update(address="git@other.example.com:x.git")
    done = work(operation)
    assert done["outcome"] == "failed" and "changed or deleted" in done["reason"]
    operation.refresh_from_db()
    assert not operation.result


def test_the_worker_asks_again_whose_repository_it_is(world: Any, host: Any) -> None:  # noqa: F811
    repository = confirmed(world.a1)
    operation = started(repository)
    Repository.objects.filter(pk=repository.pk).update(project=world.b1)
    with pytest.raises(ApplicationError) as moved:
        work(operation)
    repository.delete()
    with pytest.raises(ApplicationError) as gone:
        work(operation)
    assert moved.value.non_retryable and gone.value.non_retryable
    assert moved.value.message == gone.value.message
    assert "DoesNotExist" not in gone.value.message
    assert host.asked == []


@pytest.mark.parametrize("state", [S.CANCELED, S.SUCCEEDED, S.NEEDS_ATTENTION])
def test_a_check_that_is_over_is_not_run(world: Any, host: Any, state: str) -> None:  # noqa: F811
    operation = started(confirmed(world.a1))
    Operation.objects.filter(pk=operation.pk).update(state=state)
    with pytest.raises(ApplicationError):
        work(operation)
    assert host.asked == []


def test_another_kind_of_operation_is_not_run_as_a_check(world: Any, host: Any) -> None:  # noqa: F811
    operation = started(confirmed(world.a1))
    Operation.objects.filter(pk=operation.pk).update(action_type="noop.echo")
    with pytest.raises(ApplicationError):
        work(operation)
    assert host.asked == []


def test_two_modules_cannot_register_one_action() -> None:
    from django.core.exceptions import ImproperlyConfigured

    from fleet.operations.actions import ACTIONS, register

    register("host.discover", ACTIONS["host.discover"])  # the same one: `ready()` ran again
    with pytest.raises(ImproperlyConfigured):
        register("host.discover", ACTIONS["source.repository.verify"])
