"""One person cannot use up the numbers of repositories: a number never comes back."""

import socket
import threading
import time
from typing import Any

import pytest
from django.core.cache import cache
from django.db import connection

from base.configuration.models import Setting
from base.configuration.values import forget, settings_value
from base.tests.authority_helpers import world  # noqa: F401
from base.tests.m02_world import ensure_roles
from source import api
from source.tests.repository_helpers import add, api_of, names, of  # noqa: F401

pytestmark = pytest.mark.django_db
REAL_LOOKUP = socket.getaddrinfo  # before any fixture answers instead


@pytest.fixture(autouse=True)
def _ready(names: Any) -> None:  # noqa: F811
    ensure_roles()
    cache.clear()  # the counts of other tests' people


def test_a_person_adds_so_many_a_day_and_deleting_gives_nothing_back(world: Any) -> None:  # noqa: F811
    assert settings_value("source.new_repositories_per_day") == 100
    Setting.objects.filter(key="source.new_repositories_per_day").update(value="2")
    forget()
    dev = api_of("dev", "developer", project=world.a1)

    def new(n: int) -> Any:
        return add(dev, world.a1, f"git@git.example.com:a/{n}.git", use="submodule")

    first = new(1)
    assert first.status_code == 201
    assert dev.delete(of(first.json()["id"])).status_code == 204
    assert new(2).status_code == 201
    refused = new(3)
    assert refused.status_code == 429 and "in one day" in str(refused.json())
    assert dev.get(of(0).rsplit("/", 1)[0] + "/").status_code == 200  # only adding is limited
    assert add(api_of("boss"), world.b1).status_code == 201  # each person by themselves


@pytest.mark.django_db(transaction=True)
def test_requests_at_the_same_moment_do_not_pass_the_number(
    world: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    Setting.objects.filter(key="source.new_repositories_per_day").update(value="2")
    forget()
    fake = socket.getaddrinfo

    def lookup(host: str, *args: Any, **kwargs: Any) -> Any:
        answers = fake if str(host).endswith(".example.com") else REAL_LOOKUP  # the database
        return answers(host, *args, **kwargs)

    def slow(self: Any) -> float:  # between reading the count and writing it
        time.sleep(0.3)
        return time.time()

    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    monkeypatch.setattr(api.NewRepositoryThrottle, "timer", slow)
    dev = api_of("dev", "developer", project=world.a1)
    answers: list[int] = []

    def save(n: int) -> None:
        try:
            address = f"git@git.example.com:a/{n}.git"
            answers.append(add(dev, world.a1, address, use="submodule").status_code)
        finally:
            connection.close()

    threads = [threading.Thread(target=save, args=(n,)) for n in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert len(answers) == 6 and sum(one != 429 for one in answers) == 2
