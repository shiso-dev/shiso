"""How many fetches one trigger link starts, and that calls of it do not wait for each other."""

from datetime import timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.db import connection
from django.utils import timezone

from base.audit.models import AuditEvent
from base.tests.authority_helpers import world  # noqa: F401
from base.tests.m02_world import ensure_roles
from base.tests.outbox_helpers import committed
from fleet.operations.models import Operation
from source import trigger_links
from source.models import Repository
from source.tests.checking_helpers import git, working  # noqa: F401
from source.tests.repository_helpers import api_of, names, of  # noqa: F401
from source.tests.trigger_helpers import call, end_operations, fetches, new_link, path_of

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _roles(git: Any) -> None:  # noqa: F811
    ensure_roles()
    cache.clear()


def answer(path: str) -> tuple[int, bytes, dict[str, str]]:
    got = call(path)
    headers = {name: value for name, value in got.headers.items() if name != "Date"}
    return got.status_code, got.content, headers


def started(path: str, calls: int) -> None:
    for _ in range(calls):
        assert call(path).status_code == 202
        end_operations()


def test_a_link_starts_twelve_fetches_an_hour(world: Any) -> None:  # noqa: F811
    first, second = working(world.a1), working(world.a2)
    path, other_path = path_of(new_link(first)), path_of(new_link(second))
    usual = answer(path)
    end_operations()
    started(path, 11)
    assert len(fetches()) == 12
    audited = AuditEvent.objects.count()
    assert answer(path) == usual and usual[0] == 202
    assert len(fetches()) == 12 and AuditEvent.objects.count() == audited
    started(other_path, 1)  # another repository has its own count
    assert len(fetches()) == 13
    Operation.objects.update(created_at=timezone.now() - timedelta(minutes=61))
    started(path, 1)
    assert len(fetches()) == 14


def test_fetch_now_of_a_person_neither_counts_nor_is_held_back(world: Any) -> None:  # noqa: F811
    repository = working(world.a1)
    boss = api_of("boss")
    path = path_of(new_link(repository, boss))

    def fetch_now() -> None:
        assert boss.post(of(repository.pk, "fetch"), {}, format="json").status_code == 200
        end_operations()

    for _ in range(3):
        fetch_now()
    started(path, 13)
    assert len(fetches()) == 3 + 12
    fetch_now()
    assert len(fetches()) == 3 + 12 + 1


@committed
def test_a_call_does_not_wait_while_another_holds_the_repository(world: Any) -> None:  # noqa: F811
    repository = Repository.objects.create(
        project=world.a1, address="git@git.example.com:acme/erp.git",
        host="git.example.com", path="acme/erp", state="works",
    )  # fmt: skip
    path = path_of(trigger_links.create(repository))
    holder = connection.copy()
    try:
        holder.set_autocommit(False)
        with holder.cursor() as cursor:
            cursor.execute(
                "SELECT 1 FROM source_repository WHERE id = %s FOR UPDATE", [repository.pk]
            )
        with connection.cursor() as cursor:  # a call that waits fails here and does not hang
            cursor.execute("SET lock_timeout = '3s'")
        got = call(path)
        assert (got.status_code, got.content) == (202, b"")
        assert not Operation.objects.exists()
    finally:
        holder.rollback()
        holder.close()
        with connection.cursor() as cursor:
            cursor.execute("RESET lock_timeout")
