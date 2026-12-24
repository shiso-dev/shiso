"""The same calls with the real rclone and a real storage server (the CI job `storage`). Elsewhere
these tests are skipped; where `SHISO_NEEDS_STORAGE` is set, a missing program fails them."""

import os
import shutil
import socket
import ssl
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from base.backup_storage import connection, s3, services
from base.backup_storage.kinds import KINDS
from base.backup_storage.models import Destination
from base.backup_storage.rclone import Storage
from base.tests.backup_storage_helpers import (  # noqa: F401
    NAME,
    certificate,
    names,
    needs,
    serve,
)
from base.tests.backup_storage_helpers import Storage as MadeUp

# host:port without TLS, and a login that may do everything; the job has made the three buckets
SERVER, LOGIN = (os.environ.get(f"SHISO_TEST_STORAGE_{x}", "") for x in ("ADDRESS", "LOGIN"))


def with_tls(pem: Path, address: str) -> int:
    """A port that takes TLS off and passes on to `address`: the servers of the tests have none."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(pem)
    listening = socket.create_server(("127.0.0.1", 0))
    host, _, port = address.rpartition(":")

    def one(link: socket.socket) -> None:
        with context.wrap_socket(link, server_side=True) as inside:
            with socket.create_connection((host, int(port))) as far:
                back = threading.Thread(target=connection._pass_on, args=(far, inside))
                back.start()
                connection._pass_on(inside, far)
                back.join()

    def every() -> None:
        while True:
            link, _ = listening.accept()
            threading.Thread(target=one, args=(link,), daemon=True).start()

    threading.Thread(target=every, daemon=True).start()
    return int(listening.getsockname()[1])


def leads_to(monkeypatch: Any, pem: Path, port: int) -> None:
    monkeypatch.setenv("SSL_CERT_FILE", str(pem))
    monkeypatch.setattr(
        connection, "connect", lambda a, p: socket.create_connection(("127.0.0.1", port), 5)
    )


def tried(bucket: str, login: str) -> services.Tested:
    key, _, secret = login.partition(":")
    where = Destination(
        name="x", kind="s3", endpoint=f"https://{NAME}", bucket=bucket, folder="odoo",
        access_key_id=key,
    )  # fmt: skip
    remote = s3.remote(where, secret)
    with connection.forwarder(remote.place, allow_private=False, seconds=40) as port:
        return services._try_out(KINDS["s3"], Storage(remote, port, time.monotonic() + 40))


@pytest.mark.parametrize(
    ("bucket", "protection", "reason"),
    [
        ("plain", "changeable", s3.NO_LOCK),
        ("governance", "changeable", s3.GOVERNANCE),
        ("compliance", "unchangeable", ""),
    ],
)
def test_what_a_real_bucket_is(
    tmp_path: Path,
    monkeypatch: Any,
    names: Any,  # noqa: F811
    bucket: str,
    protection: str,
    reason: str,
) -> None:
    needs(shutil.which("rclone") and SERVER, "rclone and a storage server are not here")
    pem = certificate(tmp_path, NAME)
    leads_to(monkeypatch, pem, with_tls(pem, SERVER))
    found = tried(bucket, LOGIN)
    assert (found.ok, found.protection, found.reason) == (True, protection, reason)


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_the_real_rclone_follows_no_redirect_to_this_machine(
    tmp_path: Path,
    monkeypatch: Any,
    names: Any,  # noqa: F811
    scheme: str,
) -> None:
    needs(shutil.which("rclone"), "rclone is not here")
    pem, inside, storage = certificate(tmp_path, NAME), MadeUp(), MadeUp()
    serve(inside, None if scheme == "http" else pem)
    storage.redirects = f"{scheme}://127.0.0.1:{inside.port}/inside"
    serve(storage, pem)
    leads_to(monkeypatch, pem, storage.port)
    with pytest.raises(connection.StorageError):
        tried("plain", "key:secret")
    assert storage.asked and not inside.asked
