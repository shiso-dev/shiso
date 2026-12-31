"""`python -m source.git_service --port 8080 --starter FD`: a small HTTP server for one caller on a
private network. A POST to one of FIELDS takes and gives JSON. The starter starts it, as a user
without rights; it runs no Git, and asks the starter for a process of its own for each call."""

import argparse
import contextlib
import errno
import http.server
import ipaddress
import json
import os
import socket
import sys
import threading
import time
import traceback
from collections import defaultdict
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

from source.git_service.changes import Turns, compare
from source.git_service.number import number
from source.git_service.processes import protect
from source.git_service.rules import (
    BAD_CALL,
    FIELDS,
    LARGEST_LIST,
    LARGEST_MESSAGE,
    REASONS,
    Call,
    Refused,
    read_call,
)

SPARE_SECONDS = 10  # for a process beyond the limit of its call, which it holds itself
# The calls that the service answers itself, from the lists of several repositories.
WHOLE: dict[str, Callable[[Any, Call], Any]] = {"/number": number, "/compare": compare}


class Starter:
    """The service's side of `source.git_service.starter`."""

    def __init__(self, control: socket.socket) -> None:
        self.control = control
        self.locks: defaultdict[int, threading.Lock] = defaultdict(threading.Lock)
        self.turns = Turns()  # for the calls that hold whole commits

    def _ask(
        self, what: str, number: int, seconds: float | None, said: bytes = b"",
        most: int = LARGEST_MESSAGE,
    ) -> bytes:  # fmt: skip
        """What the program for this request answers, once it and its connection have ended."""
        deadline = None if seconds is None else time.monotonic() + seconds
        mine, theirs = socket.socketpair()
        with mine:
            with theirs:
                socket.send_fds(self.control, [f"{what} {number}".encode()], [theirs.fileno()])
            answer = bytearray()
            mine.settimeout(seconds)
            with contextlib.suppress(ConnectionError):  # it ended early, or never started
                mine.sendall(said)
                mine.shutdown(socket.SHUT_WR)
                while len(answer) <= most + 1:
                    if deadline is not None:
                        mine.settimeout(max(0.001, deadline - time.monotonic()))
                    if not (more := mine.recv(65536)):
                        break
                    answer += more
        return bytes(answer)

    def _clean(self, number: int) -> None:
        """What a call leaves takes the space of all others. If it cannot be removed, or there is no
        room for a process to do it, the container ends with this service, and starts empty."""
        deadline = time.monotonic() + SPARE_SECONDS
        while (left := deadline - time.monotonic()) > 0:
            with contextlib.suppress(TimeoutError):
                if self._ask("clean", number, left) == b"clean\n":
                    return
            time.sleep(0.05)
        print("what a call left cannot be removed: the container ends", file=sys.stderr, flush=True)
        os._exit(1)

    def call(self, path: str, call: Call, body: bytes) -> bytes:
        """One call at a time for a repository, so two never share an id. Waiting counts as part of
        the call. Nothing of the id is left when the next one begins."""
        deadline, number = time.monotonic() + call.seconds, call.repository
        lock = self.locks[number]
        if not lock.acquire(timeout=min(call.seconds, threading.TIMEOUT_MAX)):
            raise Refused("busy")
        try:
            if path == "/fetch":
                self._ask("make", number, SPARE_SECONDS)
            left = deadline - time.monotonic()
            said = f"{path} {left:.3f}\n".encode() + body
            most = LARGEST_LIST if path == "/list" else LARGEST_MESSAGE
            answer = self._ask("call", number, left + SPARE_SECONDS, said, most)
            if path == "/forget" and answer[:1] == b"+":
                self._ask("end", number, None)
                if self._ask("remove", number, SPARE_SECONDS) != b"+":
                    raise Refused("failed")
        except TimeoutError:
            raise Refused("time") from None
        finally:
            self._ask("end", number, None)
            self._clean(number)
            self._ask("end", number, None)
            lock.release()
        if len(answer) > most + 1:
            raise Refused("answer")
        if answer[:1] != b"+":
            reason = answer[1:].decode(errors="replace")
            raise Refused(reason if reason in REASONS else "failed")
        return answer[1:]


class Handler(http.server.BaseHTTPRequestHandler):
    timeout = 30  # for each read of a call; the call itself brings its own limit
    starter: Starter
    number = 0  # of the repository, once it is known

    def do_POST(self) -> None:
        began = time.monotonic()
        outcome = "done"
        try:
            status, answer = 200, self._answer()
        except Refused as error:
            outcome = error.reason
            status, answer = 400 if outcome in BAD_CALL else 502, _json({"error": outcome})
        except Exception as error:  # its text may hold what the caller sent
            where = traceback.extract_tb(error.__traceback__)[-1]
            outcome = f"{type(error).__name__} at {Path(where.filename).name}:{where.lineno}"
            status, answer = 502, _json({"error": "failed"})
        what = self.path if self.path in FIELDS else "unknown"
        print(
            f"{what} {self.number} {outcome} {time.monotonic() - began:.1f}s",
            file=sys.stderr,
            flush=True,
        )
        with contextlib.suppress(OSError):  # the caller may be gone
            self.send_response(404 if what == "unknown" else status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)

    def _answer(self) -> bytes:
        began = time.monotonic()
        length = self.headers.get("Content-Length", "")
        if self.path not in FIELDS or not length.isdecimal() or int(length) > LARGEST_MESSAGE:
            raise Refused("call")
        body = self.rfile.read(int(length))
        call = read_call(body, self.path)
        self.number = call.repository
        if whole := WHOLE.get(self.path):  # more than one repository: one process after the other
            deadline = began + call.seconds
            with self.starter.turns.of(call.project, call.seconds):
                left = int(deadline - time.monotonic())
                return _json(whole(self.starter, replace(call, seconds=left)))
        return self.starter.call(self.path, call, body)

    def log_message(self, format: str, *args: object) -> None:
        """do_POST writes one line for each call; nothing the caller sent goes into the log."""


def is_own(address: str) -> bool:
    """Whether the address belongs to this container. Only the kernel's own "not here" says no: a
    program inside can cause every other error, for example by taking all free ports."""
    try:
        with socket.socket() as probe:
            probe.bind((address, 0))
    except OSError as error:
        return error.errno != errno.EADDRNOTAVAIL
    return True


ROUTES = Path("/proc/net/route")  # the kernel's table of the container's networks


def is_neighbour(address: str) -> bool:
    """Whether the address is another one of a network the container is on, and not that network's
    gateway: the host's own connections come from the gateway. Without the table nobody is."""
    try:
        rows = [line.split() for line in ROUTES.read_text("ascii").splitlines()[1:]]
    except OSError:
        return False

    def read(field: str) -> str:  # written as the machine holds the number
        return str(ipaddress.IPv4Address(int(field, 16).to_bytes(4, sys.byteorder)))

    gateways = {read(row[2]) for row in rows if int(row[2], 16)}
    networks = [
        ipaddress.IPv4Network(f"{read(row[1])}/{read(row[7])}")
        for row in rows
        if not int(row[2], 16) and int(row[7], 16)
    ]
    caller = ipaddress.IPv4Address(address)
    return address not in gateways and any(caller in network for network in networks)


class Server(http.server.ThreadingHTTPServer):
    def verify_request(self, request: Any, client_address: Any) -> bool:
        """The service asks for no proof, so only a neighbour of its network is read: not the host,
        nor anyone further away. And a program that Git started must not order something under
        another repository's number: a connection from inside the container is closed unread."""
        return not is_own(client_address[0]) and is_neighbour(client_address[0])


def _json(answer: dict[str, Any]) -> bytes:
    return json.dumps(answer, ensure_ascii=False).encode()


def main() -> None:
    parser = argparse.ArgumentParser(prog="source.git_service")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--starter", type=int, required=True, help="the connection to the starter")
    options = parser.parse_args()
    protect()
    os.set_inheritable(options.starter, False)
    Handler.starter = Starter(socket.socket(fileno=options.starter))
    Server(("", options.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
