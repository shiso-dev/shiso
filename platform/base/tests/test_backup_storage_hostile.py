"""A storage that sends without end, one that is too slow, and many tests at the same moment."""

import contextlib
import ipaddress
import json
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from django.db import DatabaseError, transaction
from django.db import connection as database

from base.backup_storage import connection, rclone, services
from base.backup_storage.models import Destination
from base.tests.authority_helpers import api_as
from base.tests.backup_storage_helpers import (  # noqa: F401
    NAME,
    PUBLIC_IP,
    names,
    of,
    storage,
)
from base.tests.invitations_grants_helpers import make_admin
from base.tests.test_backup_storage_protection import left, main, tested  # noqa: F401

pytestmark = pytest.mark.django_db
LIMIT = 200_000


def test_what_a_storage_sends_is_counted_and_the_connection_cut(
    names: Any,  # noqa: F811
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(connection, "BYTES_FROM_STORAGE", LIMIT, raising=False)
    near, far = socket.socketpair()
    monkeypatch.setattr(connection, "connect", lambda address, port: near)

    def pour() -> None:
        with contextlib.suppress(OSError):
            while True:
                far.sendall(b"x" * 65536)

    threading.Thread(target=pour, daemon=True).start()
    asked = f"CONNECT {NAME}:443 HTTP/1.1\r\n\r\n".encode()
    with connection.forwarder(connection.Place(NAME), allow_private=False, seconds=10) as port:
        got = 0
        with socket.create_connection(("127.0.0.1", port), 5) as link:
            link.sendall(asked)
            while got < 10 * LIMIT and (data := link.recv(65536)):
                got += len(data)
        assert got <= LIMIT + 100  # and the line that says the connection is there
        with socket.create_connection(("127.0.0.1", port), 5) as again:
            again.sendall(asked)
            with contextlib.suppress(OSError):
                assert not again.recv(100)  # the whole way is cut, not one connection
    far.close()


def test_the_test_file_is_removed_after_the_time_is_over(
    main: Any,  # noqa: F811
    storage: Any,  # noqa: F811
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(services, "TEST_SECONDS", 3)
    real = storage.answer

    def answer(method: str, path: str, headers: Any, data: bytes) -> Any:
        found = real(method, path, headers, data)
        if method == "PUT":  # it has the file, and says so too late
            time.sleep(5)
        return found

    storage.answer = answer
    found = services.test(main.pk)
    assert found is not None and not found.ok
    assert not left(storage)


def test_the_whole_test_still_ends_before_the_web_server_gives_up() -> None:
    assert services.TEST_SECONDS + rclone.REMOVE_SECONDS < 60


@contextlib.contextmanager
def another_session(taking: str) -> Iterator[Any]:
    """A second database session, as another web thread has one. Its lock is given back by hand:
    a closed connection goes back to the pool and keeps it."""
    other = database.copy()
    try:
        with other.cursor() as cursor:
            cursor.execute(f"SELECT {taking}(hashtext(%s))", [services.TEST_LOCK])
            yield cursor.fetchone()
            cursor.execute("SELECT pg_advisory_unlock_all()")
    finally:
        other.close()


def test_only_one_destination_is_tested_at_a_time(main: Any, storage: Any) -> None:  # noqa: F811
    """A slow storage holds a web thread: ten of them would hold every one."""
    api = api_as(make_admin("boss"))
    with another_session("pg_advisory_lock"):
        with pytest.raises(services.Busy):
            services.test(main.pk)
        said = api.post(of(main.pk, "test"))
        assert said.status_code == 409 and services.BUSY in str(said.data)
        main.refresh_from_db()
        assert main.tested_at is None and not storage.asked
    for _ in range(2):  # and it is given back
        assert api.post(of(main.pk, "test")).status_code == 200
    with another_session("pg_try_advisory_lock") as taken:
        assert taken == (True,)


def test_rclone_never_asks_for_a_compressed_answer(main: Any, storage: Any) -> None:  # noqa: F811
    """A few counted megabytes of gzip would be gigabytes in SHISO's memory."""
    services.test(main.pk)
    calls = Path(rclone.PROGRAM).with_name("rclone-calls.jsonl").read_text().splitlines()
    assert calls and all("--no-gzip-encoding" in json.loads(call)["argv"] for call in calls)


@pytest.mark.parametrize("size", [b"-5", b"-ffffffffffffffffffff"])
def test_an_answer_that_python_cannot_read_stops_no_look(
    main: Any,  # noqa: F811
    storage: Any,  # noqa: F811
    size: bytes,
) -> None:
    storage.lock()
    tested(main)
    real = storage.answer

    def answer(method: str, path: str, headers: Any, data: bytes) -> Any:
        if "object-lock" in path:
            return 200, {"Transfer-Encoding": "chunked"}, size + b"\r\nabc"
        return real(method, path, headers, data)

    storage.answer = answer
    assert services.look_again() == (0, 0, 1)
    assert tested(main)[0] is False and main.test_result == rclone.UNREACHABLE


def test_a_database_error_during_a_test_leaves_no_lock_behind(
    main: Any,  # noqa: F811
    storage: Any,  # noqa: F811
    monkeypatch: Any,
) -> None:
    real, reads = Destination.read_secret, []

    def read(self: Destination) -> str:
        reads.append(1)
        if len(reads) > 1:  # the one that opens the storage
            with database.cursor() as cursor:
                cursor.execute("SELECT no_such_column")
        return real(self)

    monkeypatch.setattr(Destination, "read_secret", read)
    with pytest.raises(DatabaseError), transaction.atomic():  # as with an Idempotency-Key
        services.test(main.pk)
    with another_session("pg_try_advisory_lock") as taken:
        assert taken == (True,)


@pytest.mark.parametrize(("lookup", "seconds"), [(5.0, 1.0), (1.0, 1.5)])
def test_the_name_lookup_counts_in_the_whole_time(
    monkeypatch: Any, lookup: float, seconds: float
) -> None:
    def slow(host: str, port: int) -> list[Any]:
        time.sleep(lookup)
        return [ipaddress.ip_address(PUBLIC_IP)]

    near, far = socket.socketpair()  # the far end says nothing
    monkeypatch.setattr(connection, "addresses_of", slow)
    monkeypatch.setattr(connection, "connect", lambda address, port: near)
    started = time.monotonic()
    with contextlib.suppress(connection.StorageError):
        place = connection.Place(NAME)
        with connection.forwarder(place, allow_private=False, seconds=seconds) as port:
            with socket.create_connection(("127.0.0.1", port), 5) as link:
                link.sendall(f"CONNECT {NAME}:443 HTTP/1.1\r\n\r\n".encode())
                while link.recv(100):
                    pass
    assert time.monotonic() - started < seconds + 0.6
    far.close()
