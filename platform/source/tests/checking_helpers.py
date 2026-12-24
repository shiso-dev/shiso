"""A Git host and the Git service in one, which answer from memory: `host.branches` is what the host
has, by name the commits from the newest to the oldest."""

from types import SimpleNamespace
from typing import Any

import pytest
from django.utils import timezone

from source import git_client
from source.git_client import Branches, Commit, Fetched, GitServiceError, OnBranch, Remote
from source.models import Repository
from source.tests.repository_helpers import confirmed


def number(name: str) -> str:
    return name.encode().hex().ljust(40, "0")


@pytest.fixture
def git(monkeypatch: pytest.MonkeyPatch, names: dict[str, str]) -> SimpleNamespace:
    state = SimpleNamespace(
        branches={"main": ["one"]}, tags={}, left_out=0, fails={}, writes=False, asked=[],
        during={}, copy={}, marks={},
    )  # fmt: skip

    def asked(what: str, *more: Any) -> None:
        state.asked.append((what, *more))
        state.during.pop(what, lambda: None)()
        if what in state.fails:
            raise GitServiceError(state.fails[what])

    def branches(
        service: str, pk: int, remote: Remote, seconds: int, tags: bool = False
    ) -> Branches:
        asked("branches", tags)
        newest = {name: number(all_[0]) for name, all_ in state.branches.items()}
        return Branches(newest, state.left_out, dict(state.tags) if tags else {})

    def can_write(service: str, pk: int, remote: Remote, seconds: int) -> bool:
        asked("can_write")
        return bool(state.writes)

    def host_key(*args: Any) -> str:
        asked("host_key")
        return "ssh-ed25519 " + "A" * 68

    def fetch(
        service: str, pk: int, mark: str, remote: Remote, names: list[str], tags: list[str],
        seconds: int, size: int,
    ) -> Fetched:  # fmt: skip
        asked("fetch", sorted(names), sorted(tags), size)
        state.copy = {name: list(state.branches[name]) for name in names}
        newest = {name: number(all_[0]) for name, all_ in state.copy.items()}
        return Fetched(newest, 7, {name: state.tags[name] for name in tags})

    def commits(
        service: str, pk: int, mark: str, known: dict[str, list[str]], count: int, seconds: int
    ) -> dict[str, OnBranch]:
        asked("commits", sorted(known), count)
        found = {}
        for name, had in known.items():
            has = [number(one) for one in state.copy[name]]
            # The newest is the one with the highest number of its name's order in the list.
            newest = [
                Commit(number(one), f"Title {one}", "A", 1_700_000_000 + len(has) - place)
                for place, one in enumerate(state.copy[name][:count])
            ]
            found[name] = OnBranch(newest, [one for one in had if one not in has])
        return found

    for one in (branches, can_write, host_key, fetch, commits):
        monkeypatch.setattr(git_client, one.__name__, one)
    return state


def working(project: Any, **fields: Any) -> Repository:
    """A repository that was verified and is due."""
    repository = confirmed(project, **fields)
    Repository.objects.filter(pk=repository.pk).update(state="works", next_look_at=timezone.now())
    repository.refresh_from_db()
    return repository
