"""The programs that a client's server gets from SHISO beside its agent (`PROGRAMS`). A release
does not contain them. SHISO downloads each pinned file from its publisher once, keeps the unpacked
program in its filestore under the program's sum, and serves it to the agents, which take it only
with the sum in the signed list (`manifest.json`)."""

import bz2
import contextlib
import fcntl
import hashlib
import json
import os
import platform
import re
import socket
import ssl
import stat
import tempfile
import time
from collections.abc import Iterator
from http.client import HTTPException, HTTPSConnection
from pathlib import Path
from typing import Any, BinaryIO, NamedTuple
from urllib.parse import urljoin, urlsplit

from django.conf import settings
from django.core.cache import cache

from base.deadline import Tether, run_within


class Program(NamedTuple):
    version: str
    source: str  # where its publisher offers a file of this version
    hosts: tuple[str, ...]  # the publisher's own: a redirect leads nowhere else
    files: dict[tuple[str, str], tuple[str, str]]  # system, processor: file and its SHA-256


# The one list of what SHISO downloads and hands on. restic's sums are copied from SHA256SUMS of
# its publisher's release; a new version means new lines here and in THIRD_PARTY.md. "linux": the
# same file for every system.
PROGRAMS = {
    "restic": Program(
        "0.20.0",
        "https://github.com/restic/restic/releases/download/v{version}/{file}",
        ("github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"),
        {
            ("linux", "amd64"): (
                "restic_0.20.0_linux_amd64.bz2",
                "0ccd9fa7885074a24603b051e01bf9bd8b5e45d6a1791e9d9887e9e9372107f7",
            ),
            ("linux", "arm64"): (
                "restic_0.20.0_linux_arm64.bz2",
                "1188daded239bccb5952a01d2ad33e77a0d3dc34f9d9fc1e7fdda618d44938ef",
            ),
        },
    ),
}
MAX_ARCHIVE = 64 * 1024 * 1024
MAX_PROGRAM = 128 * 1024 * 1024  # what an agent takes (release.MaxBinaryBytes)
MODE = 0o755  # of a kept program: SHISO runs it too, and only its owner writes it
MAX_REDIRECTS = 4
TIMEOUT = 600.0  # seconds, for one archive
LONGEST_PAUSE = 6 * 3600
SOONEST = 300  # seconds between two tries, whoever asks
LOCK = ".lock"
STATE = "fleet.restic"  # in the cache: the pause and the reason, the same for every process


class Refused(Exception):
    """Why SHISO kept nothing, in its own words."""


class File(NamedTuple):
    program: str
    name: str  # the publisher's
    sha256: str  # of the publisher's file


class Entry(NamedTuple):
    sha256: str
    size: int


def files() -> dict[str, File]:
    """Every file of the list, by the name under which the signed list names the program in it."""
    return {
        f"{program}-{system}-{arch}": File(program, *file)
        for program, row in PROGRAMS.items()
        for (system, arch), file in row.files.items()
    }


def folder() -> Path:
    return Path(settings.MEDIA_ROOT) / "tools"


def _manifest() -> dict[str, Any]:
    try:
        text = (Path(settings.SHISO_AGENT_DIST_DIR) / "manifest.json").read_text()
        found = json.loads(text)
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def release_version() -> str:
    """The version of the release that SHISO serves. An agent takes programs only at this one."""
    return str(_manifest().get("version", ""))


def named(name: str) -> Entry | None:
    """What the signed list of the release that SHISO serves says about a program."""
    try:
        entry = _manifest()["files"][name]
        found = Entry(entry["sha256"], entry["size"])
        ok = re.fullmatch(r"[0-9a-f]{64}", found.sha256) and 0 < found.size <= MAX_PROGRAM
    except (KeyError, TypeError):
        return None
    return found if ok else None


def kept(name: str) -> Path | None:
    """The file of the program that the signed list names, once SHISO has it."""
    if (entry := named(name)) is None:
        return None
    path = folder() / entry.sha256
    if not path.is_file() or (found := path.stat()).st_size != entry.size:
        return None
    if stat.S_IMODE(found.st_mode) != MODE:
        with contextlib.suppress(OSError):  # not its owner: the agents are served all the same
            path.chmod(MODE)
    return path


def _sound(name: str) -> BinaryIO | None:
    """The kept file, opened, once what was read through this handle has the sum of the signed
    list. One that differs is deleted."""
    if (path := kept(name)) is None:
        return None
    try:
        handle = path.open("rb")
    except OSError:
        return None
    if hashlib.file_digest(handle, "sha256").hexdigest() == path.name:
        return handle
    handle.close()
    with contextlib.suppress(OSError):
        path.unlink(missing_ok=True)
    return None


def opened(program: str) -> BinaryIO | None:
    """A program for SHISO's own server, to run through this handle; the caller closes it."""
    arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(platform.machine(), "")
    return _sound(f"{program}-linux-{arch}")


def path_of(program: str) -> Path | None:
    """Where the program for SHISO's own server is, once its content was compared."""
    if (held := opened(program)) is None:
        return None
    held.close()
    return Path(held.name)


def _missing(program: str = "") -> list[str]:
    return [
        name
        for name, file in files().items()
        if program in ("", file.program) and named(name) and not kept(name)
    ]


def failure(program: str) -> str:
    """Why the latest download kept nothing, while the program is still missing."""
    return str(cache.get(STATE, {}).get("reason", "")) if _missing(program) else ""


def failed_at() -> float:
    return float(cache.get(STATE, {}).get("at", 0))


def problem(program: str) -> str:
    """ "" once SHISO has what the signed list names, else one sentence with what to do."""
    if not _missing(program):
        return ""
    why = failure(program) or "it is still downloading it"
    return (
        f"SHISO does not have {program} yet ({why}): try again later, or on a server without "
        "internet add the publisher's file with manage.py get_programs --file."
    )


def pause(tries: int) -> int:
    return min(60 << min(tries, 16), LONGEST_PAUSE)


def wanted(*, pause: int | None = None) -> None:
    """A server waits for it: the next run tries, unless one has just done so."""
    state = cache.get(STATE)
    if state and time.time() - state["at"] >= (SOONEST if pause is None else pause):
        cache.set(STATE, state | {"next": 0}, None)


def tls() -> ssl.SSLContext:
    return ssl.create_default_context()


class _Connection(HTTPSConnection):
    """Its socket is held by the tether from the start, so the time limit always ends it."""

    def __init__(self, host: str, port: int, tether: Tether) -> None:
        super().__init__(host, port, timeout=60, context=tls())
        self.tether = tether

    def connect(self) -> None:
        raw = self.tether.hold(socket.create_connection((self.host, self.port), self.timeout))
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)  # type: ignore[attr-defined]


def _get(url: str, hosts: tuple[str, ...], tether: Tether) -> tuple[int, str, bytes]:
    """One answer: its status, where it redirects to, and at most one byte more than the limit."""
    where = urlsplit(url)
    if where.scheme != "https" or where.hostname not in hosts:
        raise Refused("the publisher sent a redirect that SHISO does not follow")
    connection = _Connection(where.hostname, where.port or 443, tether)
    try:
        path = where.path + (f"?{where.query}" if where.query else "")
        connection.request("GET", path, headers={"User-Agent": "SHISO"})
        response = connection.getresponse()
        body = response.read(MAX_ARCHIVE + 1) if response.status == 200 else b""
        return response.status, response.headers.get("Location", ""), body
    finally:
        connection.close()


def _follow(url: str, hosts: tuple[str, ...], tether: Tether) -> bytes:
    for _ in range(MAX_REDIRECTS + 1):
        status, location, body = _get(url, hosts, tether)
        if status in (301, 302, 303, 307, 308):
            url = urljoin(url, location)
        elif status != 200:
            raise Refused(f"the publisher answered {status}")
        elif len(body) > MAX_ARCHIVE:
            raise Refused("the download is too long")
        else:
            return body
    raise Refused("the publisher sent too many redirects")


def download(name: str) -> bytes:
    """The publisher's file of a program, once it is the pinned one."""
    file = files()[name]
    row = PROGRAMS[file.program]
    url = row.source.format(version=row.version, file=file.name)
    tether = Tether()
    try:
        packed = run_within(TIMEOUT, tether, lambda: _follow(url, row.hosts, tether))
    except TimeoutError:
        raise Refused("the download did not end in time") from None
    except (OSError, HTTPException, ValueError):
        raise Refused("SHISO could not reach the publisher over https") from None
    if hashlib.sha256(packed).hexdigest() != file.sha256:
        raise Refused(f"{file.name} is not the pinned one: its SHA-256 differs")
    return packed


def unpack(packed: bytes, limit: int) -> bytes:
    """At most `limit` bytes; a larger program is refused without being unpacked further."""
    unpacker = bz2.BZ2Decompressor()
    try:
        program = unpacker.decompress(packed, limit + 1)
    except OSError:
        raise Refused("the archive cannot be unpacked") from None
    if len(program) > limit:
        raise Refused("the program is larger than it may be")
    if not unpacker.eof:
        raise Refused("the archive is cut off")
    return program


@contextlib.contextmanager
def _locked(*, wait: bool) -> Iterator[bool]:
    """One process at a time writes in the folder. False: another one is at it."""
    try:
        folder().mkdir(parents=True, exist_ok=True)
        handle = (folder() / LOCK).open("w")
    except OSError:
        raise Refused("SHISO cannot write in its filestore") from None
    with handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        yield True


def _keep(name: str, packed: bytes) -> None:
    """Unpack, compare with the signed list, write beside and move in place."""
    if (entry := named(name)) is None:
        raise Refused(f"the signed list of this build does not name {name}")
    program = unpack(packed, entry.size)
    if hashlib.sha256(program).hexdigest() != entry.sha256:
        raise Refused("the program is not the one in the signed list")
    try:
        with tempfile.NamedTemporaryFile(dir=folder(), prefix=".", delete=False) as beside:
            try:
                beside.write(program)
                beside.flush()
                os.fsync(beside.fileno())
                os.chmod(beside.name, MODE)  # the web process reads it, whoever wrote it
                os.replace(beside.name, folder() / entry.sha256)
            finally:
                Path(beside.name).unlink(missing_ok=True)
    except OSError:
        raise Refused("SHISO cannot write in its filestore") from None


def _drop_others() -> None:
    """What the signed list no longer names goes. The caller holds the lock."""
    names = {entry.sha256 for name in files() if (entry := named(name))}
    if not names:
        return
    for path in folder().iterdir():
        if path.name not in names | {LOCK}:
            path.unlink(missing_ok=True)


def fetch() -> str:
    """Get what is missing. "" or why not; while a pause lasts, the reason of the last try."""
    state = cache.get(STATE, {})
    if time.time() < state.get("next", 0):
        return str(state.get("reason", "")) if _missing() else ""
    try:
        if not _missing() and not folder().exists():
            return ""
        with _locked(wait=False) as mine:
            if not mine:
                return ""
            for name in files():  # a changed file of the right size is missing too
                if held := _sound(name):
                    held.close()
            for name in _missing():
                _keep(name, download(name))
            _drop_others()
    except Refused as refused:
        tries = state.get("tries", 0) + 1
        now = time.time()
        state = {"tries": tries, "at": now, "next": now + pause(tries), "reason": str(refused)}
        cache.set(STATE, state, None)
        return str(refused)
    cache.delete(STATE)
    return ""


def add(path: Path) -> str:
    """The publisher's archive that an administrator brought: the same checks. Its name."""
    try:
        with path.open("rb") as handle:
            packed = handle.read(MAX_ARCHIVE + 1)
    except OSError as exc:
        raise Refused(f"cannot read {path}: {exc.strerror}") from None
    digest = hashlib.sha256(packed).hexdigest()
    name = next((n for n, file in files().items() if file.sha256 == digest), None)
    if name is None:
        raise Refused(f"{path.name} is not the pinned one: its SHA-256 differs")
    with _locked(wait=True):
        _keep(name, packed)
    return name
