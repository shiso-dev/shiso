"""What a call may hold, and the reasons a call can fail for. The caller uses the same rules for
the answers (`source.git_client`)."""

import base64
import binascii
import ipaddress
import json
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# The largest call and the largest answer: a branch takes about 80 bytes, so this is room for some
# 100,000 of them. A host that names more ends in an error, not in a full memory.
LARGEST_MESSAGE = 8 * 1024 * 1024

# Each repository has a user id of its own in the service's container, whose image has a name for
# each of them, because ssh works for no user without one. The last id is the end of what Docker
# without root gives a container.
FIRST_ID, LAST_ID = 20001, 65533
MOST_REPOSITORIES = LAST_ID - FIRST_ID + 1
MAKERS = 9998  # the group that may make a folder among the copies; no call ever has it
NOBODY = 65534

BAD_CALL = {
    "call": "The Git service does not know this call.",
    "address": "This address cannot be used. Use https://host/path or git@host:path, without a "
    "password.",
    "ip": "The checked IP address is not one.",
    "host_key": "SSH needs the key of the Git host, HTTPS has none.",
    "key": "SSH needs an Ed25519 key without a passphrase, HTTPS takes none.",
    "repository": "The repository's number is not one.",
    "number": f"The Git service can keep {MOST_REPOSITORIES:,} repositories apart, and SHISO has "
    "had more.",
    "branch": "This is not the name of a branch.",
}
FAILED = {
    "host_unknown": "The Git host did not prove that it is the one on record.",
    "unreachable": "The Git host could not be reached.",
    "redirect": "The address leads to another one. Use that one instead.",
    "key_refused": "The Git host refuses the key.",
    "not_found": "The Git host has no such repository, or does not show it.",
    "branch_gone": "The Git host has no such branch.",
    "sha256": "This repository uses Git's SHA-256 numbers, which SHISO does not support.",
    "old_form": "The Git host only offers an old form of HTTPS that SHISO does not use.",
    "answer": "The Git host names more branches than SHISO can read.",
    "size": "The repository is larger than the limit.",
    "time": "The Git host took longer than the limit.",
    "busy": "Another call for this repository took the whole time.",
    "failed": "Git could not read the repository.",
}
REASONS = BAD_CALL | FAILED


class Refused(Exception):
    """A call that fails, with one of REASONS. It never carries text from outside."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def id_of(repository: int) -> int:
    """The user and the group that everything of this repository runs as."""
    return FIRST_ID + repository - 1


def copy_of(store: Path, repository: int) -> Path:
    return store / f"{repository}.git"


COMMIT = re.compile(r"[0-9a-f]{40}")
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_HOST = rf"(?P<host>{_LABEL}(?:\.{_LABEL})*)"
_PORT = r"(?::(?P<port>[1-9][0-9]{0,4}))?"
_USER = r"(?P<user>[A-Za-z0-9_][A-Za-z0-9._-]{0,63})@"
_PATH = r"[A-Za-z0-9._~%+/-]{0,500}"
HTTPS = re.compile(rf"https://{_HOST}{_PORT}/(?P<path>[A-Za-z0-9._~]{_PATH})")
SSH = re.compile(rf"ssh://{_USER}{_HOST}{_PORT}/(?P<path>[A-Za-z0-9._~]{_PATH})")
SSH_SHORT = re.compile(rf"{_USER}{_HOST}:(?P<path>[A-Za-z0-9._~/]{_PATH})")
HOST_KEY = re.compile(
    r"(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(256|384|521)) [A-Za-z0-9+/]{40,2000}={0,2}"
)
# What Git itself forbids in a name (git-check-ref-format), and spaces of any kind.
_NOT_IN_BRANCH = re.compile(r"[\s~^:?*\[\\]|\.\.|@\{|//")


@dataclass(frozen=True)
class Address:
    ssh: bool
    host: str
    port: int
    url: str  # put together again from the parts that were checked


def read_address(text: Any) -> Address:
    if not isinstance(text, str):
        raise Refused("address")
    if found := HTTPS.fullmatch(text):
        host, port = found["host"].lower(), int(found["port"] or 443)
        address = Address(False, host, port, f"https://{host}:{port}/{found['path']}")
    elif found := SSH.fullmatch(text):
        host, port = found["host"].lower(), int(found["port"] or 22)
        address = Address(True, host, port, f"ssh://{found['user']}@{host}:{port}/{found['path']}")
    elif found := SSH_SHORT.fullmatch(text):
        host = found["host"].lower()
        address = Address(True, host, 22, f"{found['user']}@{host}:{found['path']}")
    else:
        raise Refused("address")
    if address.port > 65535 or len(address.host) > 253:
        raise Refused("address")
    return address


def check_address(text: Any, ip: str) -> Address:
    """Git's libraries read a host such as 127.1 or 0x7f000001 as an IP address and then dial it
    without asking which IP was checked. So a host is a name, or exactly the checked IP."""
    address = read_address(text)
    if not address.host.rpartition(".")[2][0].isalpha() and address.host != ip:
        raise Refused("address")
    return address


def check_ip(text: Any) -> str:
    try:
        if not isinstance(text, str) or "%" in text:
            raise ValueError
        return str(ipaddress.ip_address(text))
    except ValueError:
        raise Refused("ip") from None


def is_branch(name: Any) -> bool:
    return (
        isinstance(name, str)
        and name.isprintable()
        and 0 < len(name.encode()) <= 250  # with ".lock" still a file name
        and name not in ("@", "HEAD")
        and not name.startswith(("-", "/", "refs/"))
        and not name.endswith(("/", "."))
        and not _NOT_IN_BRANCH.search(name)
        and not any(part.startswith(".") or part.endswith(".lock") for part in name.split("/"))
    )


def _strings(data: bytes, count: int) -> tuple[list[bytes], bytes]:
    """`count` strings in SSH's form, a length and the bytes, and what follows them."""
    found = []
    for _ in range(count):
        (length,) = struct.unpack_from(">I", data)
        if length > len(data) - 4:
            raise ValueError
        found.append(data[4 : 4 + length])
        data = data[4 + length :]
    return found, data


def read_key(text: Any) -> bytes:
    """An unencrypted Ed25519 key in OpenSSH's file format, as the fields ssh-agent takes."""
    try:
        first, *lines, last = text.strip().splitlines()
        if "OPENSSH PRIVATE KEY" not in first or "OPENSSH PRIVATE KEY" not in last:
            raise ValueError
        data = base64.b64decode("".join(lines), validate=True)
        if not data.startswith(b"openssh-key-v1\0"):
            raise ValueError
        (cipher, _, _), data = _strings(data[15:], 3)
        (_, private), _ = _strings(data[4:], 2)  # the 4 bytes are the number of keys
        (kind, public, secret), _ = _strings(private[8:], 3)  # after two equal check numbers
        if (cipher, kind, len(public), len(secret)) != (b"none", b"ssh-ed25519", 32, 64):
            raise ValueError
    except (AttributeError, ValueError, struct.error, binascii.Error):
        raise Refused("key") from None
    return b"".join(struct.pack(">I", len(one)) + one for one in (kind, public, secret, b""))


@dataclass(frozen=True)
class Call:
    address: Address
    ip: str
    host_key: str
    key: bytes = field(repr=False)
    seconds: float
    repository: int
    branches: tuple[str, ...] = ()
    size: int = 0


def _positive(value: Any, reason: str) -> int:
    if type(value) is not int or not 0 < value < 2**63:
        raise Refused(reason)
    return value


def _repository(value: Any) -> int:
    if _positive(value, "repository") > MOST_REPOSITORIES:
        raise Refused("number")
    return int(value)


def read_json(body: bytes, fields: set[str]) -> dict[str, Any]:
    """An object with exactly these fields; anything else is a ValueError."""
    try:
        found = json.loads(body)
    except RecursionError:
        raise ValueError("nested too deeply") from None
    if not isinstance(found, dict) or set(found) != fields:
        raise ValueError("other fields")
    return found


def _identity(address: Address, host_key: Any, key: Any) -> tuple[str, bytes]:
    if not address.ssh:
        if host_key is not None:
            raise Refused("host_key")
        if key is not None:
            raise Refused("key")
        return "", b""
    if not isinstance(host_key, str) or not HOST_KEY.fullmatch(host_key):
        raise Refused("host_key")
    return host_key, read_key(key)


def _names(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise Refused("call")
    if not all(is_branch(name) for name in value):
        raise Refused("branch")
    if len(set(value)) != len(value):
        raise Refused("call")
    return tuple(value)


EVERY = {"repository", "address", "ip", "seconds"}
FIELDS = {
    "/host-key": EVERY,
    "/branches": EVERY | {"host_key", "key"},
    "/can-write": EVERY | {"host_key", "key"},
    "/fetch": EVERY | {"host_key", "key", "branches", "size"},
}


def read_call(body: bytes, path: str) -> Call:
    try:
        said = read_json(body, FIELDS[path])
    except ValueError:
        raise Refused("call") from None
    number = _repository(said["repository"])
    ip = check_ip(said["ip"])
    address = check_address(said["address"], ip)
    if path in ("/host-key", "/can-write") and not address.ssh:
        raise Refused("address")
    host_key, key = "", b""
    if path != "/host-key":
        host_key, key = _identity(address, said["host_key"], said["key"])
    seconds = _positive(said["seconds"], "call")
    if path != "/fetch":
        return Call(address, ip, host_key, key, seconds, number)
    names, size = _names(said["branches"]), _positive(said["size"], "call")
    return Call(address, ip, host_key, key, seconds, number, names, size)
