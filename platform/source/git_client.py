"""The caller's side of the Git service. An answer comes from a process that reads hostile data, so
every field is checked here again, and nothing but what fits is passed on.

The service is named by its address: an installation may run more than one, and they share nothing.
Each call names the repository by number: the service keeps the calls of two repositories apart.
The key goes into the call and nowhere else; keep it out of anything that is stored."""

import base64
import http.client
import json
import socket
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from base.deadline import Tether, run_within
from source.git_service.rules import (
    COMMIT,
    HOST_KEY,
    LARGEST_MESSAGE,
    REASONS,
    is_branch,
    read_json,
)

GRACE_SECONDS = 30  # beyond the call's own limit: to end Git and to check the size
NO_ANSWER = "The Git service gave no valid answer."


class GitServiceError(Exception):
    """`reason` is one of the service's REASONS, or "service"; the text is for a person."""

    def __init__(self, reason: str) -> None:
        super().__init__(REASONS.get(reason, NO_ANSWER))
        self.reason = reason


@dataclass(frozen=True)
class Remote:
    """A repository at its host. `ip` is the address the caller has checked; SSH needs `host_key`
    ("ssh-ed25519 AAAA...") and `key` (OpenSSH's format, no passphrase), HTTPS takes neither."""

    address: str
    ip: str
    host_key: str | None = None
    key: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class Branches:
    commits: dict[str, str]
    left_out: int  # branches whose name SHISO does not take


@dataclass(frozen=True)
class Fetched:
    commits: dict[str, str]
    size: int  # of the whole copy, in bytes


def host_key(service: str, repository: int, address: str, ip: str, seconds: int) -> str:
    """The key an SSH host shows, not confirmed by anybody."""
    body = {"repository": repository, "address": address, "ip": ip, "seconds": seconds}
    key: str = _call(service, "/host-key", body, seconds, _host_key)
    return key


def can_write(service: str, repository: int, remote: Remote, seconds: int) -> bool:
    """Whether the host lets the key push. An error is no answer: never take it for a "no"."""
    can: bool = _call(
        service, "/can-write", _body(repository, remote, seconds), seconds, _can_write
    )
    return can


def branches(service: str, repository: int, remote: Remote, seconds: int) -> Branches:
    answer = _call(
        service, "/branches", _body(repository, remote, seconds), seconds, _commits("left_out")
    )
    return Branches(answer["branches"], answer["left_out"])


def fetch(
    service: str, repository: int, remote: Remote, names: list[str], seconds: int, size: int
) -> Fetched:
    """Bring the copy of `repository` up to date for these branches."""
    body = _body(repository, remote, seconds) | {"branches": names, "size": size}
    answer = _call(service, "/fetch", body, seconds, _commits("size"))
    if answer["branches"].keys() != set(names):
        raise GitServiceError("service")
    return Fetched(answer["branches"], answer["size"])


def _body(repository: int, remote: Remote, seconds: int) -> dict[str, Any]:
    return {
        "repository": repository,
        "address": remote.address,
        "ip": remote.ip,
        "host_key": remote.host_key,
        "key": remote.key,
        "seconds": seconds,
    }


def _call(
    service: str, path: str, body: dict[str, Any], seconds: int, checked: Callable[[bytes], Any]
) -> Any:
    # No address is configured, or one that promises TLS, which this client does not speak: the key
    # goes to nobody. The service is reached inside SHISO's own network only.
    if not service.startswith("http://"):
        raise GitServiceError("service")
    tether = Tether()
    limit = seconds + GRACE_SECONDS
    try:
        status, answer = run_within(limit, tether, lambda: _post(service, path, body, tether))
        if status == 200:
            if len(answer) > LARGEST_MESSAGE:
                raise ValueError
            return checked(answer)
        reason = read_json(answer, {"error"})["error"]
    except (OSError, http.client.HTTPException, ValueError):
        raise GitServiceError("service") from None
    raise GitServiceError(reason if isinstance(reason, str) and reason in REASONS else "service")


def _post(service: str, path: str, body: dict[str, Any], tether: Tether) -> tuple[int, bytes]:
    url = urlsplit(service)
    connection = http.client.HTTPConnection(url.hostname or "", url.port)
    connection.sock = tether.hold(socket.create_connection((url.hostname, url.port), 10))
    connection.sock.settimeout(None)  # `run_within` holds the limit
    try:
        connection.request("POST", path, json.dumps(body).encode())
        answer = connection.getresponse()
        return answer.status, answer.read(LARGEST_MESSAGE + 1)
    finally:
        connection.close()


# What each call may answer; anything else is a ValueError.


def _host_key(body: bytes) -> str:
    key = read_json(body, {"host_key"})["host_key"]
    if not isinstance(key, str) or not HOST_KEY.fullmatch(key):
        raise ValueError
    base64.b64decode(key.partition(" ")[2], validate=True)  # a ValueError when it is not base64
    return key


def _can_write(body: bytes) -> bool:
    can = read_json(body, {"can_write"})["can_write"]
    if not isinstance(can, bool):
        raise ValueError
    return can


def _commits(number: str) -> Callable[[bytes], dict[str, Any]]:
    """A list of branches with their commits, and one plain number."""
    return lambda body: _checked_commits(body, number)


def _checked_commits(body: bytes, number: str) -> dict[str, Any]:
    answer = read_json(body, {"branches", number})
    commits, value = answer["branches"], answer[number]
    if type(value) is not int or not 0 <= value < 2**63 or not isinstance(commits, dict):
        raise ValueError
    for name, commit in commits.items():
        if not is_branch(name) or not isinstance(commit, str) or not COMMIT.fullmatch(commit):
            raise ValueError
    return answer
