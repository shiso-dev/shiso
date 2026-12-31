"""The starter for tests that run as an ordinary user, who cannot switch: everything runs as that
one user, the end of an id is the end of the programs that were started for it, and the service
takes calls from its own machine. What the switch itself does is tried in the real container, in
scripts/acceptance/git_service.sh. The product has no way to turn it off."""

import contextlib
import ctypes
import os
import signal
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

from source.git_service import __main__ as service
from source.git_service import starter
from source.git_service.rules import NOBODY

PR_SET_PDEATHSIG, PR_SET_CHILD_SUBREAPER = 1, 36
started: defaultdict[int, list[int]] = defaultdict(list)


def children(pid: int) -> list[int]:
    """Every living process below `pid`."""
    parents = {}
    for stat in Path("/proc").glob("[0-9]*/stat"):
        with contextlib.suppress(OSError):
            state, parent = stat.read_text().rpartition(")")[2].split()[:2]
            if state != "Z":
                parents[int(stat.parent.name)] = int(parent)
    found = [pid]
    for one in found:
        found += [child for child, parent in parents.items() if parent == one]
    return found[1:]


def start(
    command: list[str], user: int, *groups: int, stdin: int, keep: tuple[int, ...] = ()
) -> None:
    if user == NOBODY:
        command = [sys.executable, "-m", "source.tests.unswitched_starter", "service", *command[3:]]
    elif starter.CLEAN in command:  # nothing here belongs to the id, and this /tmp is large
        command = ["sh", "-c", "echo clean >&0"]
    process = subprocess.Popen(
        command, cwd=starter.CODE, stdin=stdin, stdout=subprocess.DEVNULL, pass_fds=keep
    )
    started[user].append(process.pid)


def end(user: int) -> None:
    for pid in started.pop(user, []):
        for one in [pid, *children(pid)]:
            with contextlib.suppress(OSError):
                os.kill(one, signal.SIGKILL)
    starter.reap()


def main() -> None:
    libc = ctypes.CDLL(None)
    if sys.argv[1] == "service":
        libc.prctl(PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0)  # as the container ends it
        del sys.argv[1]
        # The tests call from this machine itself, which the service refuses in two ways.
        vars(service).update(is_own=lambda address: False, is_neighbour=lambda address: True)
        service.main()
    else:
        libc.prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0)  # as the first process of a container is
        vars(starter).update(start=start, end=end)
        starter.main()


if __name__ == "__main__":
    main()
