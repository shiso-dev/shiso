"""A small message bus on PostgreSQL `LISTEN`/`NOTIFY` (decision 0170).

It writes no table: `publish` is `pg_notify`, `subscribe` holds a dedicated connection that has
issued `LISTEN`. A message that nobody is listening for is gone, so a sender subscribes to its reply
channel before it publishes the request. Both ends use their own autocommit connection, so a
message leaves at once and not when a surrounding transaction commits. It knows nothing of what
the messages mean: logs and the chatter's bell use it.
"""

import asyncio
import contextlib
import time
import weakref
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager
from types import TracebackType

import psycopg
from django.db import connections
from psycopg import sql

NOTIFY_LIMIT = 8000  # PostgreSQL refuses a NOTIFY payload of 8000 bytes or more
CHANNEL_LIMIT = 63  # and a channel name is an identifier
CONNECT_WAIT = 2.0  # seconds a waiter gives the hub to start listening before it goes on


def _connect() -> psycopg.Connection:
    s = connections["default"].settings_dict
    return psycopg.connect(
        host=s["HOST"] or None, port=s["PORT"] or None, dbname=s["NAME"], user=s["USER"],
        password=s["PASSWORD"] or None, autocommit=True, connect_timeout=2,
    )  # fmt: skip


def _check(channel: str) -> None:
    if not channel or len(channel.encode()) > CHANNEL_LIMIT:
        raise ValueError("A bus channel is 1 to 63 bytes.")


_registered: set[str] = set()


def register(channel: str) -> str:
    """Name a channel that waits in the async process. Every module does it when it is imported, so
    the one shared connection listens to all of them from the start."""
    _check(channel)
    _registered.add(channel)
    return channel


def publish(channel: str, payload: str) -> None:
    """Send `payload` (text, under `NOTIFY_LIMIT` bytes) to everyone listening on `channel`."""
    _check(channel)
    if len(payload.encode()) >= NOTIFY_LIMIT:
        raise ValueError("A bus message is under 8000 bytes; split it first.")
    with _connect() as conn:
        conn.execute("SELECT pg_notify(%s, %s)", (channel, payload))


class Subscription:
    """`with subscribe(["a"]) as sub:` listens from the moment it enters until it leaves."""

    def __init__(self, channels: list[str]) -> None:
        for c in channels:
            _check(c)
        self.channels = channels
        self.conn: psycopg.Connection | None = None

    def __enter__(self) -> "Subscription":
        self.conn = _connect()
        for c in self.channels:
            self.conn.execute(sql.SQL("LISTEN {}").format(sql.Identifier(c)))
        return self

    def __exit__(self, *exc: type[BaseException] | BaseException | TracebackType | None) -> None:
        if self.conn is not None:
            self.conn.close()

    def messages(self, timeout: float) -> Iterator[tuple[str, str]]:
        """(channel, payload) as they arrive, until `timeout` seconds from now have passed."""
        assert self.conn is not None
        deadline = time.monotonic() + timeout
        while (left := deadline - time.monotonic()) > 0:
            for note in self.conn.notifies(timeout=left, stop_after=1):
                yield note.channel, note.payload


def subscribe(channels: list[str]) -> Subscription:
    return Subscription(channels)


def publish_all(channel: str, payloads: list[str]) -> None:
    """`publish` for several payloads in order over one connection (a reply is many chunks)."""
    _check(channel)
    if any(len(p.encode()) >= NOTIFY_LIMIT for p in payloads):
        raise ValueError("A bus message is under 8000 bytes; split it first.")
    with _connect() as conn:
        for payload in payloads:
            conn.execute("SELECT pg_notify(%s, %s)", (channel, payload))


class Hub:
    """The async process's one `LISTEN` connection, shared by every held request (Odoo's bus keeps
    one per process too, so 500 waiting agents are not 500 connections). It listens on the
    registered channels and wakes whoever waits for a `(channel, payload)`. A wake-up that is
    missed (the connection was down) only delays the waiter to its timeout: what to do is always
    read again from the database, never from the message."""

    def __init__(self, channels: list[str]) -> None:
        for c in channels:
            _check(c)
        self.channels = channels
        self.waiting: dict[tuple[str, str], set[asyncio.Event]] = {}
        self.ready = asyncio.Event()
        self.task: asyncio.Task[None] | None = None

    async def _run(self) -> None:
        s = connections["default"].settings_dict
        while True:
            try:
                async with await psycopg.AsyncConnection.connect(
                    host=s["HOST"] or None, port=s["PORT"] or None, dbname=s["NAME"],
                    user=s["USER"], password=s["PASSWORD"] or None, autocommit=True,
                    connect_timeout=2,
                ) as conn:  # fmt: skip
                    for c in self.channels:
                        await conn.execute(sql.SQL("LISTEN {}").format(sql.Identifier(c)))
                    self.ready.set()
                    async for note in conn.notifies():
                        self.wake(note.channel, note.payload)
            except psycopg.Error:
                self.ready.clear()
                await asyncio.sleep(1)

    def wake(self, channel: str, payload: str) -> None:
        """Wake whoever waits for `(channel, payload)`, as a notification would."""
        for event in self.waiting.get((channel, payload), ()):
            event.set()

    @asynccontextmanager
    async def watch(
        self, channel: str, payload: str
    ) -> AsyncIterator[Callable[[float], Awaitable[bool]]]:
        """Listening for `(channel, payload)` from here on: look in the database now, then
        `await wait(timeout)` (True when it was published); nothing published since the `with`
        began is missed."""
        if self.task is None:
            self.task = asyncio.get_running_loop().create_task(self._run())
        event = asyncio.Event()
        self.waiting.setdefault((channel, payload), set()).add(event)

        async def wait(timeout: float) -> bool:
            try:
                await asyncio.wait_for(event.wait(), timeout)
            except TimeoutError:
                return False
            event.clear()  # the next wait needs a new wake-up; a set event would spin the caller
            return True

        try:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.ready.wait(), CONNECT_WAIT)
            yield wait
        finally:
            waiters = self.waiting[(channel, payload)]
            waiters.discard(event)
            if not waiters:
                del self.waiting[(channel, payload)]


_hubs: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Hub] = weakref.WeakKeyDictionary()


def hub() -> Hub:
    """The hub of the running event loop (one per process; a test's own loop gets its own)."""
    loop = asyncio.get_running_loop()
    if loop not in _hubs:
        _hubs[loop] = Hub(sorted(_registered))
    return _hubs[loop]
