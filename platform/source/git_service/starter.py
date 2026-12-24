"""`python -m source.git_service.starter --port 8080 --store FOLDER [--ca-file FILE]`: the first
process of the container, and the only one with rights: to switch the user and the group.

It gives each repository a user id of its own, so that the kernel keeps the calls of two
repositories apart. It takes five kinds of requests from the service, each with one connection
that it passes on or closes, and starts nothing but the fixed programs below, never as user 0. It
sees no address, no key and no answer, and opens no copy. One thread: a switch counts for all."""

import argparse
import contextlib
import os
import re
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

from source.git_service.rules import MAKERS, MOST_REPOSITORIES, NOBODY, copy_of, id_of

REQUEST = re.compile(rb"(call|make|remove|clean|end) ([0-9]{1,5})")
CODE = Path(__file__).resolve().parents[2]
# What an id left in the folders everybody may write to, also in folders it closed to itself, and in
# shared memory, queues and semaphores: `ipcrm` removes only what belongs to its user. One `chmod`
# for all, however many there are, and never through a link. It says "clean" when nothing is left.
CLEAN = """
exec 2>/dev/null
where="/tmp /dev/shm /dev/mqueue"
find $where -mindepth 1 -maxdepth 1 -user "$1" ! -type l -exec chmod -R 700 {} +
find $where -mindepth 1 -user "$1" -delete
ipcrm --all
[ -z "$(find $where -mindepth 1 -user "$1" -print -quit)" ] && echo clean >&0
"""


# Only an empty folder goes this way: what has the group of all copies looks into none.
REMOVE = 'rmdir -- "$1"; [ -e "$1" ] || printf + >&0'

SECONDS_TO_END = 10


class Broken(Exception):
    """A request that the service never makes, or an id that cannot be ended: the first process
    ends, and with it the whole container."""


def read_request(control: socket.socket) -> tuple[str, int, int] | None:
    """What to do, for which repository, and the connection; None when the service has ended."""
    message, descriptors, flags, _ = socket.recv_fds(control, 64, 8)
    try:
        if not message and not descriptors:
            return None
        found = REQUEST.fullmatch(message)
        if not found or flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC) or len(descriptors) != 1:
            raise Broken
        if not 1 <= int(found[2]) <= MOST_REPOSITORIES:
            raise Broken
        return found[1].decode(), int(found[2]), descriptors.pop()
    finally:
        for one in descriptors:
            os.close(one)


def start(
    command: list[str], user: int, *groups: int, stdin: int, keep: tuple[int, ...] = ()
) -> None:
    """The switch happens before the program is loaded, and there is no way back from it."""
    subprocess.Popen(
        command,
        cwd=CODE,
        stdin=stdin,
        stdout=subprocess.DEVNULL,
        user=user,
        group=user,
        extra_groups=groups,
        pass_fds=keep,
        start_new_session=True,
    )


def reap(*_: object) -> None:
    """What lost its parent becomes a child of the first process."""
    with contextlib.suppress(ChildProcessError):
        while os.waitpid(-1, os.WNOHANG)[0]:
            pass


def _runs(user: int) -> bool:
    """In bytes: a program chooses its own name, and as text any byte could end the starter or a
    line. The kernel writes a line break in a name as `\\n`."""
    for status in Path("/proc").glob("[0-9]*/status"):
        with contextlib.suppress(OSError):
            if b"\nUid:\t%d\t" % user in status.read_bytes():
                return True
    return False


def end(user: int) -> None:
    """End every process of the id. As that id, one request to the kernel reaches all of them, also
    while they start new ones, and needs no process of its own when there is room for none. The
    kernel also says "done" when it was allowed to end nothing, so what is left is looked up. What
    somebody runs here as user 0 with `docker exec` ends too."""
    deadline = time.monotonic() + SECONDS_TO_END
    while True:
        os.seteuid(user)
        try:
            os.kill(-1, signal.SIGKILL)
        except ProcessLookupError:
            pass
        finally:
            os.seteuid(0)
        reap()
        if not _runs(user):
            return
        if time.monotonic() > deadline:
            raise Broken
        time.sleep(0.001)


def serve(control: socket.socket, call: list[str], store: Path) -> None:
    while request := read_request(control):
        what, number, connection = request
        user = id_of(number)
        if what == "end":
            end(user)
        else:
            command = call
            groups: tuple[int, ...] = ()
            if what in ("make", "remove"):  # the two moments in which something may change there
                copy, groups = str(copy_of(store, number)), (MAKERS,)
                command = ["mkdir", "-p", "-m", "700", "--", copy]
                if what == "remove":
                    command = ["sh", "-c", REMOVE, "sh", copy]
            elif what == "clean":
                command = ["sh", "-c", CLEAN, "sh", str(user)]
            try:
                start(command, user, *groups, stdin=connection)
            except (OSError, subprocess.SubprocessError) as error:  # no room for one more
                print(f"{what} not started: {type(error).__name__}", file=sys.stderr, flush=True)
        os.close(connection)


def main() -> None:
    parser = argparse.ArgumentParser(prog="source.git_service.starter")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--store", type=Path, required=True, help="folder for the copies")
    parser.add_argument("--ca-file", help="certificate authorities instead of the system's")
    options = parser.parse_args()
    os.umask(0o077)
    # The first process of a container does not hear a stop without a handler of its own. When it
    # ends, the kernel ends the whole container.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    signal.signal(signal.SIGCHLD, reap)
    control, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    python = [sys.executable, "-m"]
    service = [*python, "source.git_service", "--port", str(options.port)]
    service += ["--starter", str(theirs.fileno())]
    start(service, NOBODY, stdin=subprocess.DEVNULL, keep=(theirs.fileno(),))
    theirs.close()
    call = [*python, "source.git_service.one_call", "--store", str(options.store.resolve())]
    if options.ca_file:
        call += ["--ca-file", options.ca_file]
    try:
        serve(control, call, options.store.resolve())
    except Broken:
        print(
            "a broken request, or an id that does not end: the container ends",
            file=sys.stderr,
            flush=True,
        )
    sys.exit(1)


if __name__ == "__main__":
    main()
