"""A hard total time for one blocking attempt that talks to another machine. A socket timeout
limits each read, so a peer that sends a byte at a time, or that is slow at every step, can hold a
caller for as long as it likes; `run_within` limits the whole attempt and, when it gives up, makes
sure the attempt sends nothing more.

What the caller must guarantee: `work` makes every connection through its `Tether` (`hold` on the
raw socket the moment it exists) and calls `check` before each write it cannot take back. After
the give-up the abandoned thread then ends at once and writes nothing. A name lookup cannot be
interrupted: its thread ends when the lookup does, and `hold` stops it there. What `work` has
already written and the peer has accepted cannot be taken back; `handed_over` says it may have."""

import contextlib
import socket
import threading
from collections.abc import Callable


class Tether:
    """What an attempt shares with `run_within`: the flag that says the attempt was given up, and
    a handle on every socket it opened (a duplicate of the file descriptor, so that cutting it
    still works after TLS has taken the original over), which `cut` shuts down."""

    def __init__(self) -> None:
        self.given_up = threading.Event()
        self.handed_over = False  # set by `work` just before the last write that cannot be undone
        self._lock = threading.Lock()
        self._held: list[socket.socket] = []

    def check(self) -> None:
        if self.given_up.is_set():
            raise TimeoutError

    def hold(self, sock: socket.socket) -> socket.socket:
        """Take a raw socket under the tether; closes it and raises TimeoutError if given up."""
        with self._lock:
            if not self.given_up.is_set():
                self._held.append(sock.dup())
                return sock
        sock.close()
        raise TimeoutError

    def cut(self) -> None:
        with self._lock:
            self.given_up.set()
            for held in self._held:
                with contextlib.suppress(OSError):
                    held.shutdown(socket.SHUT_RDWR)

    def close(self) -> None:
        with self._lock:
            for held in self._held:
                held.close()
            self._held.clear()


def run_within[T](seconds: float, tether: Tether, work: Callable[[], T]) -> T:
    """Run `work`; give up after `seconds` in total: cut the tether and raise TimeoutError. An
    error `work` raises is raised here. The thread closes the tether's handles when it ends."""
    outcome: list[T] = []
    failure: list[BaseException] = []

    def target() -> None:
        try:
            outcome.append(work())
        except BaseException as exc:  # handed to the caller below
            failure.append(exc)
        finally:
            tether.close()

    thread = threading.Thread(target=target, daemon=True, name="run_within")
    thread.start()
    thread.join(seconds)
    if thread.is_alive():
        tether.cut()
        raise TimeoutError
    if failure:
        raise failure[0]
    return outcome[0]
