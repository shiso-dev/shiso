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
    HOST_KEY,
    LARGEST_MESSAGE,
    LAST_SECOND,
    REASONS,
    is_branch,
    is_commit,
    plain,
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
    tags: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Fetched:
    commits: dict[str, str]
    size: int  # of the whole copy, in bytes
    tags: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Commit:
    number: str
    title: str  # plain text of one line, as the author's name
    author: str
    at: int  # seconds since 1970


@dataclass(frozen=True)
class OnBranch:
    newest: list[Commit]
    gone: list[str]  # of the known ones: not on the branch any more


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


def branches(
    service: str, repository: int, remote: Remote, seconds: int, tags: bool = False
) -> Branches:
    body = _body(repository, remote, seconds) | {"with_tags": tags}
    answer = _call(service, "/branches", body, seconds, _refs("left_out"))
    if answer["tags"] and not tags:
        raise GitServiceError("service")
    return Branches(answer["branches"], answer["left_out"], answer["tags"])


def fetch(
    service: str,
    repository: int,
    mark: str,
    remote: Remote,
    names: list[str],
    tags: list[str],
    seconds: int,
    size: int,
) -> Fetched:
    """Bring the copy of `repository` up to date. It has these branches and tags afterwards and no
    others, so name all of them. A copy with another `mark` is not this repository's: it is removed
    first."""
    body = _body(repository, remote, seconds)
    body |= {"mark": mark, "branches": names, "tags": tags, "size": size}
    answer = _call(service, "/fetch", body, seconds, _refs("size"))
    if answer["branches"].keys() != set(names) or answer["tags"].keys() != set(tags):
        raise GitServiceError("service")
    return Fetched(answer["branches"], answer["size"], answer["tags"])


def commits(
    service: str, repository: int, mark: str, known: dict[str, list[str]], count: int, seconds: int
) -> dict[str, OnBranch]:
    """The newest `count` commits of each branch, from the copy alone. `known`: by branch, the
    commits SHISO has of it; the answer says which of them a force push took away."""
    body = {"repository": repository, "mark": mark, "known": known, "count": count}
    found: dict[str, OnBranch] = _call(
        service,
        "/commits",
        body | {"seconds": seconds},
        seconds,
        lambda answer: _on_branches(answer, known, count),
    )
    return found


def forget(service: str, repository: int, seconds: int) -> None:
    """Remove the copy of a repository that is gone. An error means that it may still be there."""
    _call(service, "/forget", {"repository": repository, "seconds": seconds}, seconds, _nothing)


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


def _nothing(body: bytes) -> None:
    read_json(body, set())


def _can_write(body: bytes) -> bool:
    can = read_json(body, {"can_write"})["can_write"]
    if not isinstance(can, bool):
        raise ValueError
    return can


def _refs(number: str) -> Callable[[bytes], dict[str, Any]]:
    """Branches and tags with their commits, and one plain number."""
    return lambda body: _checked_refs(body, number)


def _checked_refs(body: bytes, number: str) -> dict[str, Any]:
    answer = read_json(body, {"branches", "tags", number})
    value = answer[number]
    if type(value) is not int or not 0 <= value < 2**63:
        raise ValueError
    for refs in (answer["branches"], answer["tags"]):
        if not isinstance(refs, dict):
            raise ValueError
        if not all(is_branch(name) and is_commit(number) for name, number in refs.items()):
            raise ValueError
    return answer


def _on_branches(body: bytes, known: dict[str, list[str]], count: int) -> dict[str, OnBranch]:
    found = read_json(body, {"branches"})["branches"]
    if not isinstance(found, dict) or found.keys() != known.keys():
        raise ValueError
    return {name: _on_branch(one, known[name], count) for name, one in found.items()}


def _on_branch(found: Any, known: list[str], count: int) -> OnBranch:
    if not isinstance(found, dict) or found.keys() != {"commits", "gone"}:
        raise ValueError
    newest, gone = found["commits"], found["gone"]
    if not isinstance(newest, list) or not isinstance(gone, list) or len(newest) > count:
        raise ValueError
    commits = [_commit(one) for one in newest]
    if len({one.number for one in commits}) != len(commits):
        raise ValueError
    if not all(is_commit(one) for one in gone) or not set(gone) <= set(known):
        raise ValueError
    return OnBranch(commits, gone)


def _commit(found: Any) -> Commit:
    if not isinstance(found, list) or len(found) != 4:
        raise ValueError
    number, title, author, at = found
    if not is_commit(number) or type(at) is not int or not 0 <= at <= LAST_SECOND:
        raise ValueError
    if not all(isinstance(text, str) and plain(text) == text for text in (title, author)):
        raise ValueError
    return Commit(number, title, author, at)
