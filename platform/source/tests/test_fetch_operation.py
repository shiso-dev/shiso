""" "Fetch now" from the web: a look for new commits that a person starts, as an operation on the
project. Who may start one, what it waits for, and how it ends."""

import asyncio
import json
from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from django.utils import timezone
from temporalio.exceptions import ApplicationError

from base.audit.models import AuditEvent
from base.tests.authority_helpers import api_as as signed_in
from base.tests.authority_helpers import grant, make_user, world  # noqa: F401
from base.tests.m02_world import ensure_roles
from fleet.operations import services as operations
from fleet.operations.models import Operation, OutboxEvent
from source import checking
from source.models import Commit, Repository
from source.tests.checking_helpers import git, working  # noqa: F401
from source.tests.repository_helpers import (  # noqa: F401
    LIST,
    OPERATIONS,
    SSH,
    api_of,
    names,
    of,
)

pytestmark = pytest.mark.django_db
FETCH, VERIFY = "source.repository.fetch", "source.repository.verify"
S = Operation.State


@pytest.fixture(autouse=True)
def _roles(git: Any) -> None:  # noqa: F811
    ensure_roles()


def fetch(api: Any, repository: Repository) -> Any:
    return api.post(of(repository.pk, "fetch"), {}, format="json")


def verify(api: Any, repository: Repository) -> Any:
    return api.post(of(repository.pk, "verify"), {}, format="json")


def ask(api: Any, project: int, repository: int) -> Any:
    """The general way to start an operation."""
    body = {
        "action_type": FETCH, "action_version": 1, "targets": [{"type": "project", "id": project}],
        "arguments": {"repository": repository},
    }  # fmt: skip
    return api.post(OPERATIONS, body, format="json", HTTP_IDEMPOTENCY_KEY=uuid4().hex)


def started(repository: Repository) -> Operation:
    answer = fetch(api_of("starter", "developer", project=repository.project), repository)
    assert answer.status_code == 200, answer.content
    return Operation.objects.get(action_type=FETCH)


def run(name: str, *args: Any) -> Any:
    from source import jobs

    return getattr(jobs, name).__wrapped__(*args)  # without the closing of connections


def work(operation: Operation) -> Any:
    claim = run("claim_for_fetch", str(operation.pk))
    return run("fetched", str(operation.pk), run("look", claim["repository"]))


def test_it_is_an_operation_on_the_project_with_a_history(world: Any) -> None:  # noqa: F811
    repository = working(world.a1)
    operation = started(repository)
    assert operation.state == S.QUEUED  # reads only, so nobody has to approve it
    assert operation.targets == [{"type": "project", "id": world.a1.pk}]
    plan = operations.latest_revision(operation).content
    assert plan["arguments"] == {"repository": repository.pk} and SSH not in json.dumps(plan)
    event = OutboxEvent.objects.get(operation=operation)
    assert event.payload["workflow_type"] == "SourceFetchWorkflow"
    created = AuditEvent.objects.get(action="operation.created")
    assert created.actor == operation.principal and created.detail["action_type"] == FETCH


def test_a_push_shows_at_once(world: Any, git: Any) -> None:  # noqa: F811
    """Although the next look of the schedule is far away."""
    repository = working(world.a1)
    Repository.objects.update(next_look_at=timezone.now() + timedelta(hours=1), failures=4)
    git.branches = {"main": ["two", "one"]}
    operation = started(repository)
    assert work(operation) == {"outcome": "succeeded", "reason": ""}
    assert Commit.objects.filter(repository=repository).count() == 2
    operation.refresh_from_db()
    repository.refresh_from_db()
    assert operation.result == {"status": "Works"}
    assert (repository.failures, repository.looking_until) == (0, None)


@pytest.mark.parametrize(
    ("fails", "state"), [("unreachable", "unreachable"), ("service", "service")]
)
def test_a_host_that_does_not_answer_is_a_failure(  # noqa: F811
    world: Any,  # noqa: F811
    git: Any,  # noqa: F811
    fails: str,
    state: str,
) -> None:
    operation = started(working(world.a1))
    git.fails = {"branches": fails}
    assert work(operation) == {"outcome": "failed", "reason": Repository.STATES[state][2]}
    operation.refresh_from_db()
    assert not operation.result


def test_an_answer_that_does_not_count_is_a_failure(world: Any, git: Any) -> None:  # noqa: F811
    repository = working(world.a1)
    operation = started(repository)
    row = Repository.objects.filter(pk=repository.pk)
    git.during = {"branches": lambda: row.update(address="git@other.example.com:x.git")}
    done = work(operation)
    assert done["outcome"] == "failed" and "Try again" in done["reason"]


def test_the_end_is_what_the_repository_says(world: Any) -> None:  # noqa: F811
    """Without a look since the start, the word "works" ends nothing well."""
    repository = working(world.a1)
    Repository.objects.filter(pk=repository.pk).update(checked_at=timezone.now())
    operation = started(repository)
    assert run("claim_for_fetch", str(operation.pk))["repository"] == repository.pk
    assert run("fetched", str(operation.pk), "works")["outcome"] == "failed"
    assert not Operation.objects.get(pk=operation.pk).result


def test_it_waits_for_a_look_that_runs(world: Any) -> None:  # noqa: F811
    """That one may have asked the host before the push."""
    repository = working(world.a1)
    operation = started(repository)
    assert checking.claim()
    assert run("claim_for_fetch", str(operation.pk)) == {}
    Repository.objects.update(looking_until=None)
    claim = run("claim_for_fetch", str(operation.pk))
    assert claim["repository"] == repository.pk and claim["seconds"] > 60
    assert checking.claim() is None  # and the schedule leaves it alone


@pytest.mark.parametrize("state", Repository.NEEDS_PERSON)
def test_one_that_a_person_has_to_look_at_is_verified_first(  # noqa: F811
    world: Any,  # noqa: F811
    git: Any,  # noqa: F811
    state: str,
) -> None:
    repository = working(world.a1)
    boss = api_of("boss")
    Repository.objects.update(state=state)
    shown = boss.get(of(repository.pk)).json()["actions"]["fetch"]
    assert shown["allowed"] is False and shown["reason"]
    assert fetch(boss, repository).status_code == 409
    assert ask(boss, world.a1.pk, repository.pk).status_code == 409
    assert not Operation.objects.exists()
    Repository.objects.update(state="works")
    operation = started(repository)
    Repository.objects.update(state=state)  # between the button and the worker
    with pytest.raises(ApplicationError):
        run("claim_for_fetch", str(operation.pk))
    assert git.asked == []


def test_one_question_to_a_host_at_a_time(world: Any) -> None:  # noqa: F811
    boss = api_of("boss")
    first, second = working(world.a1), working(world.a2)
    assert fetch(boss, first).status_code == 200
    shown = boss.get(of(first.pk)).json()
    assert (shown["fetching"], shown["verifying"]) == (True, False)
    assert not shown["actions"]["fetch"]["allowed"] and not shown["actions"]["verify"]["allowed"]
    assert "fetching" in shown["actions"]["verify"]["reason"]
    assert [fetch(boss, first).status_code, verify(boss, first).status_code] == [409, 409]
    assert ask(boss, world.a1.pk, first.pk).status_code == 409
    assert verify(boss, second).status_code == 200
    assert fetch(boss, second).status_code == 409
    rows = {row["id"]: row for row in boss.get(LIST).json()["results"]}
    assert (rows[second.pk]["fetching"], rows[second.pk]["verifying"]) == (False, True)
    Operation.objects.update(state=S.FAILED)
    assert fetch(boss, first).status_code == 200


def test_both_kinds_share_the_places_of_a_project(world: Any) -> None:  # noqa: F811
    boss = api_of("boss")
    rows = [
        working(world.a1, address=f"https://git.example.com/oca/{n}", use="submodule")
        for n in range(4)
    ]
    started = [fetch(boss, rows[0]), verify(boss, rows[1]), fetch(boss, rows[2])]
    assert [one.status_code for one in started] == [200, 200, 200]
    for refused in (fetch(boss, rows[3]), verify(boss, rows[3])):
        assert refused.status_code == 409 and "3 checks" in refused.content.decode()


def test_only_manage_source_on_that_project_starts_one(world: Any) -> None:  # noqa: F811
    mine, theirs = working(world.a2), working(world.b1)
    both = make_user("both")
    grant(both, "developer", project=world.a1)
    grant(both, "operations", project=world.a2)
    api = signed_in(both)
    assert api.get(of(mine.pk)).json()["actions"]["fetch"]["allowed"] is False
    assert fetch(api, mine).status_code == 403
    assert ask(api, world.a2.pk, mine.pk).status_code == 403
    assert fetch(api, theirs).status_code == 404
    assert ask(api, world.b1.pk, theirs.pk).status_code == 400
    assert ask(api_of("boss"), world.a1.pk, mine.pk).status_code == 400  # another project's
    assert not Operation.objects.exists()


def test_the_worker_asks_again_whose_repository_it_is(world: Any, git: Any) -> None:  # noqa: F811
    repository = working(world.a1)
    operation = started(repository)
    Repository.objects.update(project=world.b1)
    with pytest.raises(ApplicationError) as moved:
        run("claim_for_fetch", str(operation.pk))
    assert moved.value.non_retryable and git.asked == []


@pytest.mark.parametrize("change", [{"state": S.CANCELED}, {"action_type": VERIFY}])
def test_no_other_operation_is_run_as_a_fetch(  # noqa: F811
    world: Any,  # noqa: F811
    change: dict[str, str],
) -> None:
    operation = started(working(world.a1))
    Operation.objects.update(**change)
    with pytest.raises(ApplicationError):
        run("claim_for_fetch", str(operation.pk))


@pytest.mark.integration
@pytest.mark.parametrize(
    ("claims", "look", "end"),
    [
        ([{}, {"repository": 7, "seconds": 30}], "works", ("succeeded", "")),
        ([{"repository": 7, "seconds": 30}], None, ("failed", "gone")),
    ],
)
def test_the_workflow_waits_and_lets_go(
    claims: list[dict[str, int]], look: str | None, end: tuple[str, str]
) -> None:
    """On a real Temporal: it asks again while another look runs, and a look that died frees the
    repository and closes the operation."""
    from source.tests.fetch_scenario import scenario

    done = asyncio.run(asyncio.wait_for(scenario(list(claims), look), 60))
    assert done[-1] == ("finish", *end)
    assert [what for what, *_ in done].count("claim") == len(claims)
    assert (("let_go", 7) in done) is (look is None)


def test_a_fetch_that_no_worker_takes_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    """On a real Temporal, with a queue of its own that nobody reads."""
    from source import job_workflows
    from source.tests.fetch_scenario import scenario

    monkeypatch.setattr(job_workflows, "BACKGROUND_QUEUE", f"nobody-{uuid4().hex}")
    monkeypatch.setattr(job_workflows, "IN_LINE", timedelta(seconds=2), raising=False)
    claims = [{"repository": 7, "seconds": 60}]
    done = asyncio.run(asyncio.wait_for(scenario(claims, "works", background=False), 60))
    assert ("let_go", 7) in done
    assert done[-1][:2] == ("finish", "failed") and "No worker was free" in done[-1][2]
