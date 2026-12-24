"""What the tests of repositories share: a person for each case, and a Git host that answers from
a list instead of the network."""

import socket
from types import SimpleNamespace
from typing import Any

import pytest

from base.tests.authority_helpers import api_as, grant, make_user
from base.tests.invitations_grants_helpers import make_admin
from source import git_client
from source.git_client import Branches, GitServiceError, Remote
from source.models import Repository

LIST = "/api/v1/models/source.repository/"
OPERATIONS = "/api/v1/models/operations.operation/"
SSH = "git@git.example.com:acme/x.git"
PUBLIC_IP, PRIVATE_IP = "93.184.215.14", "10.0.0.5"
HOST_KEY = "ssh-ed25519 " + "AAAAC3NzaC1lZDI1NTE5AAAAI" + "B" * 43
OTHER_HOST_KEY = "ssh-ed25519 " + "AAAAC3NzaC1lZDI1NTE5AAAAI" + "C" * 43


def of(pk: int, action: str = "") -> str:
    return f"{LIST}{pk}" + (f"/actions/{action}" if action else "")


def api_of(name: str, role: str = "", **scope: Any) -> Any:
    """An API client of one person with one grant; without a role, of an administrator."""
    if not role:
        return api_as(make_admin(name))
    user = make_user(name)
    grant(user, role, **scope)
    return api_as(user)


def add(api: Any, project: Any, address: str = SSH, **more: Any) -> Any:
    return api.post(LIST, {"project": project.pk, "address": address, **more}, format="json")


def ask_to_verify(api: Any, projects: list[int], arguments: Any, key: str) -> Any:
    """The general way to start an operation, which anybody signed in can call."""
    body = {
        "action_type": "source.repository.verify",
        "action_version": 1,
        "targets": [{"type": "project", "id": pk} for pk in projects],
        "arguments": arguments,
    }
    return api.post(OPERATIONS, body, format="json", HTTP_IDEMPOTENCY_KEY=key)


@pytest.fixture
def names(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """The address each host name has; all others have a public one."""
    known: dict[str, str] = {}

    def fake(host: str, port: Any, *args: Any, **kwargs: Any) -> list[Any]:
        ip = known.get(host, PUBLIC_IP)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    return known


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch, names: dict[str, str]) -> SimpleNamespace:
    """The Git service as `git_client` shows it. `fails` and `writes` say how the host answers,
    `asked` what it was asked, in order."""
    state = SimpleNamespace(
        fails="", write_fails="", writes=False, key=HOST_KEY, asked=[], during=None
    )

    def branches(service: str, repository: int, remote: Remote, seconds: int) -> Branches:
        state.asked.append(("branches", remote))
        if state.during:
            state.during()
        if state.fails or (remote.host_key and remote.host_key != state.key):
            raise GitServiceError(state.fails or "host_unknown")
        return Branches({"main": "a" * 40}, 0)

    def can_write(service: str, repository: int, remote: Remote, seconds: int) -> bool:
        state.asked.append(("can_write", remote))
        if state.write_fails:
            raise GitServiceError(state.write_fails)
        return bool(state.writes)

    def host_key(service: str, repository: int, address: str, ip: str, seconds: int) -> str:
        state.asked.append(("host_key", ip))
        return str(state.key)

    monkeypatch.setattr(git_client, "branches", branches)
    monkeypatch.setattr(git_client, "can_write", can_write, raising=False)
    monkeypatch.setattr(git_client, "host_key", host_key, raising=False)
    return state


def confirmed(project: Any, **fields: Any) -> Repository:
    """A repository with a key, whose host a person has confirmed."""
    from source import services

    repository = Repository(project=project, **{"address": SSH} | fields)
    services.add(None, repository)
    repository.host_key = HOST_KEY
    repository.save()
    return repository
