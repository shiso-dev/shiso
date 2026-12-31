"""The one way from SHISO to a storage server. The address is looked up and checked once; rclone
and `s3.py` then both go through a forwarder on this machine that leads to that address and port
and nowhere else, so neither a name that changes its answer nor a redirect leads into SHISO's own
network. What passes through is encrypted from end to end; the forwarder cannot read it."""

import contextlib
import ipaddress
import re
import socket
import socketserver
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import partial
from urllib.parse import urlsplit

from base.addresses import UnknownName, addresses_of, is_own_machine, is_public
from base.deadline import Tether, run_within

CONNECT_SECONDS = 10
HEAD_LIMIT = 8 * 1024  # bytes of a CONNECT request
# What one forwarder takes from a storage; a test of a destination moves a few kilobytes.
BYTES_FROM_STORAGE = 16 * 1024 * 1024
HOST = re.compile(r"[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?", re.ASCII)

OTHER_FORM = "Use https:// and the name of the storage server, without a path or a login."
OWN_MACHINE = "This address leads to SHISO's own machine or network link."
PRIVATE = "This address leads into a private network, which has to be allowed first."
NOT_FOUND_IN_TIME = "The name of the storage server was not found in time."


class StorageError(Exception):
    """The text is for a person and holds nothing that the storage or a login could have put in."""


@dataclass(frozen=True)
class Place:
    host: str
    port: int = 443

    def __str__(self) -> str:
        return self.host if self.port == 443 else f"{self.host}:{self.port}"


def read_endpoint(text: str) -> Place:
    try:
        parts = urlsplit(text)
        host, port = parts.hostname or "", 443 if parts.port is None else parts.port
        if parts.scheme != "https" or text != text.strip() or not text.isprintable():
            raise ValueError
        if "@" in parts.netloc or parts.path.strip("/") or "?" in text or "#" in text:
            raise ValueError
        if not HOST.fullmatch(host) or not port:
            raise ValueError
        if not host.rpartition(".")[2][0].isalpha():
            ipaddress.IPv4Address(host)  # not 127.1, 2130706433 or 0x7f000001
    except (ValueError, IndexError):
        raise StorageError(OTHER_FORM) from None
    return Place(host, port)


def checked_address(place: Place, *, allow_private: bool) -> str:
    """The one address to connect to, looked up now. All of the name's must be allowed."""
    try:
        found = addresses_of(place.host, place.port)
    except (UnknownName, UnicodeError):
        raise StorageError("The name of the storage server was not found.") from None
    if any(is_own_machine(one) for one in found):
        raise StorageError(OWN_MACHINE)
    if not allow_private and not all(is_public(one) for one in found):
        raise StorageError(PRIVATE)
    return str(found[0])


def connect(address: str, port: int) -> socket.socket:
    return socket.create_connection((address, port), CONNECT_SECONDS)


def _head(link: socket.socket) -> bytes:
    """The request up to its empty line, read bytewise so that nothing behind it is swallowed."""
    head = b""
    while not head.endswith(b"\r\n\r\n") and len(head) < HEAD_LIMIT:
        if not (one := link.recv(1)):
            break
        head += one
    return head


def _pass_on(
    source: socket.socket, target: socket.socket, take: Callable[[int], bool] = lambda _: True
) -> None:
    with contextlib.suppress(OSError):
        while (data := source.recv(64 * 1024)) and take(len(data)):
            target.sendall(data)
    with contextlib.suppress(OSError):
        target.shutdown(socket.SHUT_WR)


class _Forwarder(socketserver.ThreadingTCPServer):
    daemon_threads = True
    block_on_close = False

    def __init__(
        self, place: Place, address: str, tether: Tether, most: int, over: threading.Event
    ) -> None:
        super().__init__(("127.0.0.1", 0), _Link)
        self.wanted = f"CONNECT {place.host}:{place.port} HTTP/1.".encode()
        self.address, self.port, self.tether = address, place.port, tether
        self.room, self.counting, self.over = most, threading.Lock(), over

    def take(self, size: int) -> bool:
        """Count what the storage sends, over all connections; too much cuts them all."""
        with self.counting:
            self.room -= size
            if self.room >= 0:
                return True
        self.over.set()
        self.tether.cut()
        return False

    def handle_error(self, request: object, client_address: object) -> None:
        pass  # whoever asked sees a closed connection and says so


class _Link(socketserver.BaseRequestHandler):
    server: _Forwarder

    def handle(self) -> None:
        link = self.server.tether.hold(self.request)
        link.settimeout(CONNECT_SECONDS)
        if not _head(link).startswith(self.server.wanted):
            link.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
            return
        with self.server.tether.hold(connect(self.server.address, self.server.port)) as far:
            link.settimeout(None)  # the tether ends both, after the whole time at the latest
            far.settimeout(None)
            link.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            back = threading.Thread(
                target=_pass_on, args=(far, link, self.server.take), daemon=True
            )
            back.start()
            _pass_on(link, far)
            back.join()


@contextlib.contextmanager
def forwarder(
    place: Place,
    *,
    allow_private: bool,
    seconds: float,
    most: int | None = None,
    over: threading.Event | None = None,
) -> Iterator[int]:
    """The port on this machine that leads to `place`, for at most `seconds` with the lookup, and
    for at most `most` bytes from the storage (else `BYTES_FROM_STORAGE`); more sets `over`."""
    end_at = time.monotonic() + seconds
    try:
        lookup = partial(checked_address, place, allow_private=allow_private)
        address = run_within(seconds, Tether(), lookup)
    except TimeoutError:
        raise StorageError(NOT_FOUND_IN_TIME) from None
    tether = Tether()
    most = BYTES_FROM_STORAGE if most is None else most
    server = _Forwarder(place, address, tether, most, over or threading.Event())
    end = threading.Timer(max(0.0, end_at - time.monotonic()), tether.cut)
    end.daemon = True
    end.start()
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    try:
        yield int(server.server_address[1])
    finally:
        end.cancel()
        tether.cut()
        server.shutdown()
        server.server_close()
        tether.close()
