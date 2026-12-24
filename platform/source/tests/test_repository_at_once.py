"""Two requests for one repository at the same moment: the second waits for the first, and then
counts only for the repository as it is by then."""

import threading
import time
from collections.abc import Callable
from typing import Any
from uuid import uuid4

import pytest
from django.db import connection, transaction

from base.tests.authority_helpers import world  # noqa: F401
from base.tests.m02_world import ensure_roles
from base.vault.models import Secret
from fleet.operations.models import Operation
from source import services
from source.models import Repository
from source.tests.repository_helpers import (  # noqa: F401
    PRIVATE_IP,
    api_of,
    ask_to_verify,
    confirmed,
    host,
    names,
    of,
)

pytestmark = pytest.mark.django_db(transaction=True)
HOLDS_ONE_UP = (
    "SELECT 1 FROM pg_locks WHERE NOT granted AND pg_backend_pid() = ANY(pg_blocking_pids(pid))"
)
MOVED = {"address": "git@db.example.com:x.git"}


@pytest.fixture(autouse=True)
def _roles(host: Any) -> None:  # noqa: F811
    ensure_roles()


def at_once(first: Callable[[], Any], second: Callable[[], Any]) -> tuple[int, int]:
    """The status of both. `first` has answered but is not saved yet when `second` arrives, over a
    database connection of its own; it is saved once `second` waits for it, or has ended."""
    answers: list[Any] = []

    def run() -> None:
        try:
            answers.append(second().status_code)
        except Exception as error:  # shown by the comparison in the test
            answers.append(error)
        finally:
            connection.close()

    thread = threading.Thread(target=run)
    with transaction.atomic():
        status = first().status_code
        thread.start()
        end = time.monotonic() + 30
        with connection.cursor() as cursor:
            while thread.is_alive() and time.monotonic() < end:
                cursor.execute(HOLDS_ONE_UP)
                if cursor.fetchone():
                    break
                time.sleep(0.02)
    thread.join(60)
    return status, answers[0]


def change(api: Any, repository: Repository, fields: dict[str, Any]) -> Callable[[], Any]:
    return lambda: api.patch(of(repository.pk), fields, format="json")


def test_the_tick_is_given_for_the_address_it_was_checked_with(world: Any) -> None:  # noqa: F811
    boss, dev = api_of("boss"), api_of("dev", "developer", project=world.a1)
    repository = confirmed(world.a1)
    moved, ticked = (
        change(dev, repository, MOVED),
        change(boss, repository, {"allow_internal": True}),
    )
    assert at_once(moved, ticked) == (200, 409)
    repository.refresh_from_db()
    assert (repository.address, repository.allow_internal) == (MOVED["address"], False)


def test_a_tick_that_is_there_does_not_come_back_for_a_new_address(  # noqa: F811
    world: Any,  # noqa: F811
    names: dict[str, str],  # noqa: F811
) -> None:
    names["git.example.com"] = PRIVATE_IP
    dev = api_of("dev", "developer", project=world.a1)
    repository = confirmed(world.a1, allow_internal=True)
    moved, kept = change(dev, repository, MOVED), change(dev, repository, {"allow_internal": True})
    assert at_once(moved, kept) == (200, 409)
    repository.refresh_from_db()
    assert (repository.address, repository.allow_internal) == (MOVED["address"], False)


def test_a_new_address_does_not_undo_a_tick_it_never_saw(world: Any) -> None:  # noqa: F811
    boss, dev = api_of("boss"), api_of("dev", "developer", project=world.a1)
    repository = confirmed(world.a1)
    moved, ticked = (
        change(dev, repository, MOVED),
        change(boss, repository, {"allow_internal": True}),
    )
    assert at_once(ticked, moved) == (200, 409)
    repository.refresh_from_db()
    assert repository.address != MOVED["address"] and repository.allow_internal


def test_two_requests_start_one_check(world: Any) -> None:  # noqa: F811
    repository = confirmed(world.a1)
    dev = api_of("dev", "developer", project=world.a1)

    def general() -> Any:
        return ask_to_verify(dev, [world.a1.pk], {"repository": repository.pk}, uuid4().hex)

    def button() -> Any:
        return dev.post(of(repository.pk, "verify"), {}, format="json")

    assert at_once(general, general) == (202, 409)
    Operation.objects.update(state="succeeded")
    assert at_once(general, button) == (202, 409)
    Operation.objects.update(state="succeeded")
    assert at_once(button, general) == (200, 409)
    assert Operation.objects.count() == 3


def test_two_requests_share_the_last_free_place_of_a_project(world: Any) -> None:  # noqa: F811
    dev = api_of("dev", "developer", project=world.a1)
    rows = [
        Repository.objects.create(
            project=world.a1, address=f"https://git.example.com/{n}", host="h", path=f"{n}",
            use="submodule",
        )
        for n in range(4)
    ]  # fmt: skip
    ask = [lambda row=row: dev.post(of(row.pk, "verify"), {}, format="json") for row in rows]
    assert [ask[0]().status_code, ask[1]().status_code] == [200, 200]
    assert at_once(ask[2], ask[3]) == (200, 409)
    assert Operation.objects.count() == 3


def test_two_projects_share_the_last_free_place_of_all(world: Any, settings: Any) -> None:  # noqa: F811
    settings.SHISO_WORKER_ACTIVITY_SLOTS = 2
    boss, first, second = api_of("boss"), confirmed(world.a1), confirmed(world.b1)

    def check(row: Repository) -> Callable[[], Any]:
        return lambda: boss.post(of(row.pk, "verify"), {}, format="json")

    assert at_once(check(first), check(second)) == (200, 409)
    assert Operation.objects.count() == 1


@pytest.mark.parametrize("key_first", [True, False])
def test_a_new_key_and_a_deletion_leave_no_key(world: Any, key_first: bool) -> None:  # noqa: F811
    """Without an old key: replacing one would already make the deletion wait."""
    boss = api_of("boss")
    repository = confirmed(world.a1)
    Secret.objects.filter(name=services.key_name(repository.pk)).delete()
    Repository.objects.update(public_key="")

    def key() -> Any:
        return boss.post(of(repository.pk, "new_key"), {}, format="json")

    def delete() -> Any:
        return boss.delete(of(repository.pk))

    came = at_once(key, delete) if key_first else at_once(delete, key)
    assert not Repository.objects.exists()
    assert not Secret.objects.filter(name=services.key_name(repository.pk)).exists()
    assert came == ((200, 204) if key_first else (204, 404))


def test_a_change_or_a_second_deletion_of_a_deleted_one_finds_nothing(world: Any) -> None:  # noqa: F811
    boss = api_of("boss")
    first, second = confirmed(world.a1), confirmed(world.a2)
    use = {"use": "submodule"}
    assert at_once(lambda: boss.delete(of(first.pk)), change(boss, first, use)) == (204, 404)
    gone = of(second.pk)
    assert at_once(lambda: boss.delete(gone), lambda: boss.delete(gone)) == (204, 404)
    third = of(confirmed(world.a1).pk)
    verify = at_once(
        lambda: boss.delete(third), lambda: boss.post(f"{third}/actions/verify", {}, format="json")
    )
    assert verify == (204, 400)  # "The project has no such repository."
    assert not Operation.objects.exists()
