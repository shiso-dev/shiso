"""restic run on SHISO's own host, to look into a store on S3 storage. It gets an environment made
from nothing and one way out, the forwarder; it writes nothing into the store. What it prints is
matched and never passed on."""

import contextlib
import os
import re
import resource
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import IO, BinaryIO
from urllib.parse import quote

from base.backup_storage import connection
from base.backup_storage.kinds import KINDS
from base.backup_storage.models import Destination
from base.backup_storage.rclone import TRUST
from fleet.agents import tools

# These limits are read at each use.
MOST_FROM_STORAGE = 2 * 1024**3  # restic reads the whole index of a store
MOST_MANIFEST = 512 * 1024**2  # the job's own limit
MOST_LIST = 8 * 1024**2  # as Python objects it takes about twenty times this
# What a hostile store can make restic ask of SHISO's own host; the bytes on the wire do not say it.
MOST_MEMORY = 4 * 1024**3
MOST_LIST_MEMORY = 2 * 1024**3  # restic reserves about 1.2 GB of it in addresses when it starts
MOST_SAID_WRITTEN = 8 * 1024**2  # its error output goes into a file
LOOK_SECONDS = 300  # for everything that one look asks
MOST_SAID = 64 * 1024
# restic's exit codes, from 0.17 on
NO_STORE, WRONG_KEY = 10, 12
REFUSED = re.compile(
    rb"access ?denied|invalidaccesskeyid|access key id you provided|signature ?"
    rb"(doesnotmatch|we calculated)",
    re.IGNORECASE,
)


class CouldNotLook(Exception):
    """Nothing is known. `why` is a fixed word; `reached`: the store answered before this; `slow`:
    the look's whole time was used up."""

    def __init__(self, why: str, *, reached: bool = False, slow: bool = False) -> None:
        super().__init__(why)
        self.why, self.reached, self.slow = why, reached, slow


class NoStoreThere(Exception):
    """restic reached the storage, was let in and found no store."""


@dataclass(frozen=True)
class Store:
    program: BinaryIO
    address: str
    env: dict[str, str] = field(repr=False)
    end: float
    over: threading.Event  # the storage sent more than it may

    def read(self, *words: str, most: int, take: Callable[[bytes], object]) -> None:
        """Hand what restic prints to `take`, or raise."""
        program = f"/proc/self/fd/{self.program.fileno()}"
        argv = [
            program, "-r", self.address, "-o", "s3.bucket-lookup=path", "--no-lock", "--no-cache",
            *words,
        ]  # fmt: skip
        memory = MOST_MEMORY
        if words[0] == "snapshots":
            memory = min(memory, MOST_LIST_MEMORY)
        with tempfile.TemporaryFile() as said:
            code = self._run(argv, said, most, take, memory)
            if self.over.is_set():
                raise CouldNotLook("too_much")
            late = time.monotonic() >= self.end
            if not late:
                if code == NO_STORE:
                    raise NoStoreThere
                if code == WRONG_KEY:
                    raise CouldNotLook("wrong_key")
            if late or code:
                # restic may try a refused login again until the time is over
                raise _why(said, late)

    def _run(
        self,
        argv: list[str],
        said: IO[bytes],
        most: int,
        take: Callable[[bytes], object],
        memory: int,
    ) -> int:
        try:
            process = subprocess.Popen(  # noqa: S603
                argv, executable=argv[0], env=self.env, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=said, pass_fds=(self.program.fileno(),),
            )  # fmt: skip
        except OSError:
            raise CouldNotLook("no_restic") from None
        with process:
            late = threading.Timer(max(0.0, self.end - time.monotonic()), process.kill)
            late.start()
            got = 0
            try:
                # not by `preexec_fn`: threads are running
                for limit, most_of_it in (
                    (resource.RLIMIT_AS, memory),
                    (resource.RLIMIT_FSIZE, MOST_SAID_WRITTEN),
                ):
                    with contextlib.suppress(ProcessLookupError):
                        resource.prlimit(process.pid, limit, (most_of_it, most_of_it))
                assert process.stdout is not None
                while data := process.stdout.read(64 * 1024):
                    got += len(data)
                    if got > most:
                        raise CouldNotLook("too_much")
                    take(data)
                return process.wait()
            finally:
                late.cancel()
                process.kill()


def _why(said: IO[bytes], late: bool) -> CouldNotLook:
    """What restic's error output says about a run that failed; none of it is passed on."""
    said.seek(0)
    text = said.read(MOST_SAID)
    # one broken file ends the whole list, though the storage answered
    if not late and b"failed to load snapshot" in text:
        return CouldNotLook("unreadable", reached=True)
    return CouldNotLook("login" if REFUSED.search(text) else "unreachable", slow=late)


@contextlib.contextmanager
def opened(destination: Destination, password: str, path: str) -> Iterator[Store]:
    """The store at `path` of this destination, through a forwarder of its own."""
    if not (secret := destination.read_secret()):
        raise CouldNotLook("login")
    if (program := tools.opened("restic")) is None:
        raise CouldNotLook("no_restic")
    with program:
        kind = KINDS[destination.kind]
        assert kind.remote is not None  # S3 has one
        end = time.monotonic() + LOOK_SECONDS
        over = threading.Event()
        try:
            remote = kind.remote(destination, secret)
            with connection.forwarder(
                remote.place, allow_private=destination.allow_private, seconds=LOOK_SECONDS,
                most=MOST_FROM_STORAGE, over=over,
            ) as port:  # fmt: skip
                # as the job's `resticAddress`: restic reads it as a URL, so every sign is escaped
                address = f"s3:https://{remote.place}/{quote(f'{remote.root}/{path}', safe='/')}"
                env = {
                    "HOME": "/nonexistent",
                    **{name: os.environ[name] for name in TRUST if os.environ.get(name)},
                    "HTTPS_PROXY": f"http://127.0.0.1:{port}",
                    "AWS_ACCESS_KEY_ID": destination.access_key_id,
                    "AWS_SECRET_ACCESS_KEY": secret,
                    "AWS_DEFAULT_REGION": remote.options["region"],
                    "RESTIC_PASSWORD": password,
                }
                yield Store(program, address, env, end, over)
        except connection.StorageError:  # the address is not one to connect to
            raise CouldNotLook("unreachable") from None
