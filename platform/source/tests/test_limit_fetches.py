"""One client cannot take all that fetches repositories: neither the background's lanes nor the
places of "Verify" and "Fetch now"."""

import threading
import time
from typing import Any

import pytest
from django.db import connection, transaction

from base.configuration.models import Setting
from base.configuration.values import forget, settings_value
from base.tests.authority_helpers import world  # noqa: F401
from base.tests.m02_world import ensure_roles
from fleet.operations.models import Operation
from source import checking, services
from source.models import Repository
from source.tests.checking_helpers import git, working  # noqa: F401
from source.tests.repository_helpers import api_of, confirmed, names, of  # noqa: F401
from source.tests.test_repository_at_once import HOLDS_ONE_UP

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _roles(git: Any) -> None:  # noqa: F811
    ensure_roles()


def limit(value: int) -> None:
    Setting.objects.filter(key="source.fetches_per_client").update(value=str(value))
    forget()


def due(project: Any, count: int) -> list[Repository]:
    return [
        working(project, address=f"https://git.example.com/{project.pk}/{n}.git", use="submodule")
        for n in range(count)
    ]


def claimed() -> list[int]:
    found = []
    while claim := checking.claim():
        found.append(Repository.objects.get(pk=claim.repository).project.client_id)
    return found


def test_six_looks_of_one_client_run_at_once_and_others_go_on(
    world: Any,  # noqa: F811
) -> None:
    assert settings_value("source.fetches_per_client") == 6
    due(world.a1, 5)
    due(world.a2, 3)  # the same client
    due(world.b1, 1)
    found = claimed()
    assert found.count(world.a.pk) == 6 and found.count(world.b.pk) == 1


def test_a_deleted_repository_holds_its_place_until_its_look_is_over(
    world: Any,  # noqa: F811
) -> None:
    limit(1)
    first, _ = due(world.a1, 2)
    assert checking.claim_one(first.pk)
    first.refresh_from_db()  # as the API reads it, under its lock
    services.remove(None, first)
    assert checking.claim() is None


@pytest.mark.django_db(transaction=True)
def test_two_claims_at_the_same_moment_do_not_pass_the_number(
    world: Any,  # noqa: F811
) -> None:
    limit(1)
    due(world.a1, 2)
    second: list[Any] = []

    def claim() -> None:
        try:
            second.append(checking.claim())
        finally:
            connection.close()

    thread = threading.Thread(target=claim)
    with transaction.atomic():
        assert checking.claim()
        thread.start()
        end = time.monotonic() + 30
        with connection.cursor() as cursor:
            while thread.is_alive() and time.monotonic() < end:
                cursor.execute(HOLDS_ONE_UP)
                if cursor.fetchone():
                    break
                time.sleep(0.02)
    thread.join(60)
    assert second == [None]


def test_the_places_of_verify_are_not_used_up_by_one_client(world: Any) -> None:  # noqa: F811
    limit(2)
    boss = api_of("boss")
    mine = [confirmed(world.a1), confirmed(world.a2)]
    third = due(world.a2, 1)[0]

    def verify(repository: Repository) -> Any:
        return boss.post(of(repository.pk, "verify"), {}, format="json")

    assert [verify(one).status_code for one in mine] == [200, 200]
    refused = verify(third)
    assert refused.status_code == 409 and "for this client" in str(refused.json())
    assert verify(confirmed(world.b1)).status_code == 200
    assert Operation.objects.count() == 3


def test_on_a_small_worker_one_client_leaves_a_place(world: Any, settings: Any) -> None:  # noqa: F811
    settings.SHISO_WORKER_ACTIVITY_SLOTS = 8  # four places for all
    boss = api_of("boss")
    mine = [*due(world.a1, 2), *due(world.a2, 2)]

    def verify(repository: Repository) -> Any:
        return boss.post(of(repository.pk, "verify"), {}, format="json")

    assert [verify(one).status_code for one in mine[:3]] == [200, 200, 200]
    refused = verify(mine[3])
    assert refused.status_code == 409 and "for this client" in str(refused.json())
    assert verify(confirmed(world.b1)).status_code == 200
