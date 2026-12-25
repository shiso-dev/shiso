"""What a Git host or a slow name server cannot do to SHISO: very many branches, a key that gets
the right to write later, and lookups that hold the web's threads."""

import socket
import threading
import time
from datetime import timedelta
from typing import Any

import pytest
from django.db import connection
from django.utils import timezone

from base.configuration.models import Setting
from base.tests.authority_helpers import world  # noqa: F401
from base.tests.m02_world import ensure_roles
from source import addresses, checking, services
from source.addresses import ip_of, parse
from source.models import Branch, BranchCommit, Commit, Repository
from source.tests.checking_helpers import git, working  # noqa: F401
from source.tests.repository_helpers import add, api_of, names  # noqa: F401

pytestmark = pytest.mark.django_db
REAL_LOOKUP = socket.getaddrinfo  # before any fixture answers instead


@pytest.fixture(autouse=True)
def _roles(names: Any) -> None:  # noqa: F811
    ensure_roles()


def setting(key: str, value: int) -> None:
    Setting.objects.filter(key=key).update(value=str(value))
    from base.configuration.values import forget

    forget()


def look(repository: Repository) -> Repository:
    checking.look(repository.pk)
    repository.refresh_from_db()
    return repository


def branches(count: int) -> dict[str, list[str]]:
    return {f"b{n}": ["one"] for n in range(count)}


def asked(git: Any) -> list[str]:  # noqa: F811
    return [what for what, *_ in git.asked]


def test_too_many_branches_are_not_fetched_until_they_are_few_enough(
    world: Any,  # noqa: F811
    git: Any,  # noqa: F811
) -> None:
    setting("source.most_branches", 10)
    git.branches = branches(10)
    repository = look(working(world.a1))
    assert repository.state == "works"
    git.branches = branches(11)
    git.asked.clear()
    look(repository)
    assert repository.state == "branches" and "fetch" not in asked(git)
    assert repository.get_state_display() == "More branches than the limit in the settings"
    assert Branch.objects.filter(repository=repository, gone_since=None).count() == 10
    git.branches = branches(3)
    Repository.objects.update(next_look_at=timezone.now())  # nobody has to do anything
    assert checking.claim()
    assert look(repository).state == "works"
    assert Branch.objects.filter(repository=repository, gone_since=None).count() == 3


def test_branches_that_cannot_be_named_count_and_verify_says_it_too(
    world: Any,  # noqa: F811
    git: Any,  # noqa: F811
) -> None:
    setting("source.most_branches", 10)
    git.branches, git.left_out = branches(8), 3
    repository = working(world.a1)
    assert services.verify(repository.pk) == "branches"
    assert look(repository).state == "branches" and "fetch" not in asked(git)


def test_a_gone_branch_stays_for_the_days_of_the_setting(world: Any, git: Any) -> None:  # noqa: F811
    git.branches = {"main": ["one"], "old": ["one"]}
    repository = look(working(world.a1))
    del git.branches["old"]
    look(repository)
    gone = Branch.objects.filter(repository=repository, name="old")
    gone.update(gone_since=timezone.now() - timedelta(days=89))
    assert checking.prune_commits() == 0 and gone.exists()
    gone.update(gone_since=timezone.now() - timedelta(days=91))
    assert checking.prune_commits() == 2 and not gone.exists()


def test_a_key_that_may_write_later_is_noticed_within_a_day(world: Any, git: Any) -> None:  # noqa: F811
    repository = look(working(world.a1))
    git.writes, git.asked = True, []
    look(repository)  # asked less than a day ago
    assert asked(git) == ["branches"] and repository.state == "works"
    Repository.objects.update(write_asked_at=timezone.now() - timedelta(hours=25))
    look(repository)
    assert repository.state == "key_writes" and "can_write" in asked(git)


def test_the_question_is_one_a_day(world: Any, git: Any) -> None:  # noqa: F811
    repository = working(world.a1)
    assert services.verify(repository.pk) == "works"
    repository.refresh_from_db()
    Repository.objects.update(write_asked_at=timezone.now() - timedelta(hours=25))
    git.asked.clear()
    look(repository)
    look(repository)
    assert asked(git).count("can_write") == 1


def test_over_https_there_is_no_question(world: Any, git: Any) -> None:  # noqa: F811
    repository = look(working(world.a1, address="https://git.example.com/acme/shop.git"))
    Repository.objects.update(write_asked_at=timezone.now() - timedelta(days=9))
    git.asked.clear()
    look(repository)
    assert asked(git) == ["branches"]


@pytest.mark.django_db(transaction=True)
def test_ten_slow_saves_of_one_person_hold_one_thread(
    world: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release, looked, answers = threading.Event(), [], []

    def slow(host: str, port: Any, *args: Any, **kwargs: Any) -> list[Any]:
        if not str(host).endswith(".example.com"):
            return REAL_LOOKUP(host, port, *args, **kwargs)  # the database of a new thread
        looked.append(host)
        if host.startswith("slow"):
            release.wait(60)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.14", port))]

    monkeypatch.setattr(socket, "getaddrinfo", slow)
    monkeypatch.setattr(addresses, "LOOKUP_SECONDS", 60)  # the first one waits on
    dev = api_of("dev", "developer", project=world.a1)
    other = api_of("other", "developer", project=world.b1)

    def save(n: int) -> None:
        try:
            answers.append(
                add(dev, world.a1, f"git@slow{n}.example.com:a/{n}.git", use="submodule")
            )
        finally:
            connection.close()

    threads = [threading.Thread(target=save, args=(n,)) for n in range(10)]
    try:
        for thread in threads:
            thread.start()
        end = time.monotonic() + 30
        while len(answers) < 9 and time.monotonic() < end:
            time.sleep(0.05)
        assert [a.status_code for a in answers] == [400] * 9 and len(looked) == 1
        assert "still looking up" in str(answers[0].json()["address"])
        assert add(other, world.b1).status_code == 201  # somebody else is not held up
    finally:
        release.set()
        for thread in threads:
            thread.join(60)
    assert add(dev, world.a1, "git@after.example.com:a/b.git").status_code == 201


def test_the_prune_leaves_no_commit_without_a_branch(world: Any, git: Any) -> None:  # noqa: F811
    repository = look(working(world.a1))
    Branch.objects.filter(repository=repository).delete()  # as a look or another prune can
    checking.prune_commits()
    assert not Commit.objects.exists()


def test_force_pushes_do_not_pile_up_commits(world: Any, git: Any) -> None:  # noqa: F811
    setting("source.commits_per_branch", 20)
    repository = working(world.a1)
    for n in range(3):
        git.branches = {"main": [f"p{n}-{m:02}" for m in range(20)]}
        look(repository)
    assert BranchCommit.objects.filter(branch__repository=repository).count() == 20
    assert not BranchCommit.objects.filter(gone=True).exists()


def test_a_lookup_that_could_not_start_lets_the_person_try_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_thread(*args: Any) -> Any:
        raise RuntimeError("can't start new thread")

    address = parse("git@git.example.com:a/b.git")
    with monkeypatch.context() as broken:
        broken.setattr(addresses, "run_within", no_thread)
        with pytest.raises(RuntimeError):
            ip_of(address, allow_internal=False, person=7)
    assert ip_of(address, allow_internal=False, person=7)
