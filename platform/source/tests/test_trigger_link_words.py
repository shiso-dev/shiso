"""What SHISO says about a trigger link: when it checks, what the history notes, and what the
operation that a call starts reads like. The answer to the caller tells none of it."""

from typing import Any

import pytest
from django.core.cache import cache

from base.configuration.models import Setting
from base.configuration.values import forget
from base.tests.authority_helpers import world  # noqa: F401
from base.tests.m02_world import ensure_roles
from mail.models import Message
from source.models import Repository
from source.tests.checking_helpers import git, working  # noqa: F401
from source.tests.repository_helpers import api_of, names, of  # noqa: F401
from source.tests.trigger_helpers import (
    REMOVE,
    call,
    end_operations,
    fetches,
    new_link,
    path_of,
    secret_of,
)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _roles(git: Any) -> None:  # noqa: F811
    ensure_roles()
    cache.clear()


def said(repository: Repository) -> str:
    return str(api_of("boss").get(of(repository.pk)).json()["checks_by_itself"])


def interval(minutes: int) -> None:
    Setting.objects.filter(key="source.check_interval_minutes").update(value=str(minutes))
    forget()


@pytest.mark.parametrize("state", Repository.NEEDS_PERSON)
def test_a_repository_that_waits_for_a_person_promises_no_check(world: Any, state: str) -> None:  # noqa: F811
    repository = working(world.a1)
    Repository.objects.update(state=state, failures=3)
    assert said(repository) == "Not checked until this repository is verified"


@pytest.mark.parametrize(
    ("minutes", "failures", "words"),
    [
        (2, 0, "Checked every 2 minutes"),
        (1, 0, "Checked every minute"),
        (60, 0, "Checked every hour"),
        (2, 1, "Checked less often after failures, at least every hour"),
        (60, 4, "Checked every hour"),  # failures stretch nothing here
    ],
)
def test_it_says_how_often_it_is_checked(
    world: Any,  # noqa: F811
    minutes: int,
    failures: int,
    words: str,
) -> None:
    repository = working(world.a1)
    interval(minutes)
    Repository.objects.update(failures=failures)
    assert said(repository) == words


def test_the_history_notes_the_link_and_never_holds_it(world: Any) -> None:  # noqa: F811
    repository = working(world.a1)
    boss = api_of("boss")
    links = [new_link(repository, boss), new_link(repository, boss)]
    assert boss.post(of(repository.pk, REMOVE), {}, format="json").status_code == 200
    notes = Message.objects.filter(model="source.repository", record_id=str(repository.pk))
    lines = [note for note in notes.order_by("pk") if "rigger link" in note.body]
    assert [note.body for note in lines] == [
        "Trigger link created",
        "Trigger link replaced",
        "Trigger link removed",
    ]
    assert {str(note.author) for note in lines} == {"boss"}
    written = " ".join(note.body for note in notes)
    assert not [link for link in links if secret_of(link) in written]


@pytest.mark.parametrize("state", Repository.NEEDS_PERSON)
def test_the_answer_of_a_call_tells_no_state(world: Any, state: str) -> None:  # noqa: F811
    path = path_of(new_link(working(world.a1)))

    def answer() -> tuple[int, bytes, dict[str, str]]:
        got = call(path)
        headers = {name: value for name, value in got.headers.items() if name != "Date"}
        return got.status_code, got.content, headers

    usual = answer()
    end_operations()
    Repository.objects.update(state=state)
    assert answer() == usual and usual[0] == 202


def test_the_operation_says_the_link_started_it_outside_its_title(world: Any) -> None:  # noqa: F811
    assert call(path_of(new_link(working(world.a1)))).status_code == 202
    (operation,) = fetches()
    shown = api_of("boss").get(f"/api/v1/models/operations.operation/{operation.pk}").json()
    assert "(" not in shown["title"]
    assert [row["after"] for row in shown["plan_rows"]] == ["Started by the trigger link"]


def test_the_question_before_deleting_names_the_webhook(world: Any) -> None:  # noqa: F811
    view = str(api_of("boss").get("/api/v1/views/source.repository").json())
    assert "and the webhook that calls the link" in view
