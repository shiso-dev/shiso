"""Starting programs and ending them, with everything they started."""

import contextlib
import ctypes
import os
import signal
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import IO

from source.git_service.rules import Refused

PR_SET_DUMPABLE, PR_SET_CHILD_SUBREAPER = 4, 36
_started: set[int] = set()
_lock = threading.Lock()


def protect() -> None:
    """Close this process to others of its user: the keys of the open calls lie in its memory, and
    Git runs as the same user. And make every orphan below it its own child, to end it."""
    libc = ctypes.CDLL(None, use_errno=True)
    for option, value in ((PR_SET_DUMPABLE, 0), (PR_SET_CHILD_SUBREAPER, 1)):
        if libc.prctl(option, value, 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), "prctl")


def start(
    command: list[str],
    folder: Path,
    env: dict[str, str],
    stdin: IO[bytes] | int = subprocess.DEVNULL,
) -> subprocess.Popen[bytes]:
    with _lock:
        process = subprocess.Popen(
            command,
            cwd=folder,
            env=env,
            stdin=stdin,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        _started.add(process.pid)
    return process


def end(process: subprocess.Popen[bytes]) -> None:
    """End the process and its group, then whatever left the group and lost its parent."""
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()
    with _lock:
        _started.discard(process.pid)
        while strays := _strays():
            for pid in strays:
                with contextlib.suppress(OSError):
                    os.kill(pid, signal.SIGKILL)
                    os.waitpid(pid, 0)


def _strays() -> list[int]:
    """Children of this process that `start` did not start: Git itself never leaves any."""
    found = []
    for stat in Path("/proc").glob("[0-9]*/stat"):
        pid = int(stat.parent.name)
        with contextlib.suppress(OSError):
            parent = int(stat.read_bytes().rpartition(b")")[2].split()[1])
            if parent == os.getpid() and pid not in _started:
                found.append(pid)
    return found


def _read(stream: IO[bytes], most: int, into: list[bytes]) -> None:
    """Keep one byte more than `most`, so that the reader sees it was too much; drop the rest."""
    into.append(stream.read(most + 1))
    while stream.read(1024 * 1024):
        pass


def finish(
    process: subprocess.Popen[bytes], deadline: float, most: int, over: Callable[[], bool]
) -> tuple[int, bytes, bytes]:
    """Wait for the end, the deadline or `over`; returns exit code, output and errors."""
    assert process.stdout and process.stderr
    output: list[bytes] = []
    errors: list[bytes] = []
    readers = [
        threading.Thread(target=_read, args=(process.stdout, most, output), daemon=True),
        threading.Thread(target=_read, args=(process.stderr, 65536, errors), daemon=True),
    ]
    try:
        for reader in readers:
            reader.start()
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise Refused("time")
            # shortcut: the size is looked at five times a second, so a fast host passes the limit
            # by what it sends in that time; a quota on the volume if that ever matters.
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.wait(min(left, 0.2))
            if over():
                raise Refused("size")
            if process.returncode is not None:
                break
    finally:
        end(process)
        for reader in readers:
            if reader.ident is not None:  # with no room for a thread it never started
                reader.join()
        process.stdout.close()
        process.stderr.close()
    return process.returncode, output[0], errors[0]
