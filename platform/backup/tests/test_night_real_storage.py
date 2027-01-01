"""The nightly list with the real restic and a real storage server (the CI job `storage`, as
`test_look_real_storage`)."""

import resource
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from django.utils import timezone

from backup import restic, stores
from backup.models import Backup, BackupCopy, Repository
from base.backup_storage import connection, keys, s3
from base.backup_storage.models import Destination
from base.backup_storage.rclone import Storage
from base.tests.backup_storage_helpers import NAME as HOST
from base.tests.backup_storage_helpers import certificate, needs
from base.tests.test_backup_real_storage import LOGIN, SERVER, leads_to, with_tls
from base.vault import services as vault

from .look_helpers import MANIFEST, look, sum_of
from .night_helpers import age
from .test_destination_test import destination
from .test_look_real_storage import RESTIC, installed, put
from .test_send import (
    _roles,
    admin,
    backed_up,
    names,
    no_waiting,
    one_connection,
    recovery_key,
    server,
    world,
)

# the lists are read in threads of their own: they see only what was committed
pytestmark = pytest.mark.django_db(transaction=True)
__all__ = [
    "_roles", "admin", "names", "no_waiting", "one_connection", "recovery_key", "server", "world",
]  # fixtures  # fmt: skip


def asked(where: Destination, method: str, key: str) -> None:
    """One request to the storage itself, without a body."""
    secret = LOGIN.partition(":")[2]
    remote = s3.remote(where, secret)
    with connection.forwarder(remote.place, allow_private=False, seconds=40) as port:
        answer = s3._ask(Storage(remote, port, time.monotonic() + 40), method, key, {})
    assert answer.status in (200, 204), answer.text


def put_locked(tmp_path: Path, path: str, password: str, env: int) -> str:
    """As `put`, into the bucket that keeps versions."""
    real = subprocess.run

    def run(argv: list[str], **how: Any) -> Any:
        return real([word.replace("/plain/", "/governance/") for word in argv], **how)  # noqa: S603

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(subprocess, "run", run)
        return put(tmp_path, path, password, env)


def real_storage(
    server: Any, tmp_path: Path, settings: Any, monkeypatch: Any, bucket: str
) -> Destination:
    """A destination on the storage server of the job, and the real restic installed."""
    needs(RESTIC and SERVER, "restic and a storage server are not here")
    installed(tmp_path, settings)
    pem = certificate(tmp_path, HOST)
    leads_to(monkeypatch, pem, with_tls(pem, SERVER))
    key, _, secret = LOGIN.partition(":")
    where = destination(
        server.env.client, bucket=bucket, folder="nightly", access_key_id=key,
        region="us-east-1", endpoint=f"https://{HOST}",
    )  # fmt: skip
    where.set_secret(secret, None)
    return where


def real_store(
    server: Any, where: Destination, tmp_path: Path, bucket: str
) -> tuple[Repository, str, str]:
    """The environment's store with one snapshot in it, where it lies, and the snapshot."""
    made = stores.store_for(server.env, where)
    assert made is not None
    stores.make_passwords()
    store = Repository.objects.get(pk=made.pk)
    make = put if bucket == "plain" else put_locked
    in_bucket = keys.in_folder(where, store.path)
    return store, in_bucket, make(tmp_path, in_bucket, vault.get(store.secret_name), server.env.pk)


@pytest.mark.parametrize(
    ("case", "bucket", "state", "why"),
    [
        ("an honest list", "plain", "stored", ""),
        ("a broken snapshot file", "plain", "stored", "unreadable"),
        ("a delete marker on the snapshot", "governance", "missing", ""),
    ],
)
def test_a_real_list(
    admin: Any,
    server: Any,
    tmp_path: Path,
    settings: Any,
    monkeypatch: Any,
    case: str,
    bucket: str,
    state: str,
    why: str,
) -> None:
    where = real_storage(server, tmp_path, settings, monkeypatch, bucket)
    backup = backed_up(admin, server)
    Backup.objects.filter(pk=backup.pk).update(manifest_sha256=sum_of(MANIFEST))
    BackupCopy.objects.all().delete()
    store, in_bucket, snapshot = real_store(server, where, tmp_path, bucket)
    copy = BackupCopy.objects.create(
        backup=backup, destination=where, repository=store, state="stored", snapshot=snapshot,
        checked_at=timezone.now(),
    )  # fmt: skip
    look()
    copy.refresh_from_db()
    assert copy.seen_at
    if case == "a broken snapshot file":
        asked(where, "PUT", f"{in_bucket}/snapshots/{'0' * 64}")
    elif case == "a delete marker on the snapshot":
        asked(where, "DELETE", f"{in_bucket}/snapshots/{snapshot}")
    age()
    look()
    copy.refresh_from_db()
    assert (copy.state, copy.unseen_why) == (state, why)
    assert bool(Repository.objects.get(pk=store.pk).looked_at) is not bool(why)


def reserved(pid: int) -> int:
    """The addresses that the process holds, in bytes; 0 once it has ended."""
    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
        if line.startswith("VmSize:"):
            return int(line.split()[1]) * 1024
    return 0


def test_a_list_succeeds_when_its_limit_comes_after_restic_has_started(
    admin: Any, server: Any, tmp_path: Path, settings: Any, monkeypatch: Any
) -> None:
    where = real_storage(server, tmp_path, settings, monkeypatch, "plain")
    store, _, snapshot = real_store(server, where, tmp_path, "plain")
    real, waited = resource, list[int]()

    def late(pid: int, limit: int, value: tuple[int, int]) -> None:
        if limit == real.RLIMIT_AS:
            end = time.monotonic() + 30
            while (size := reserved(pid)) <= 1024**3:
                if not size or time.monotonic() >= end:
                    pytest.fail("restic was not seen above 1 GB of addresses within 30 seconds")
                time.sleep(0.005)
            waited.append(size)
        real.prlimit(pid, limit, value)

    made = SimpleNamespace(RLIMIT_AS=real.RLIMIT_AS, RLIMIT_FSIZE=real.RLIMIT_FSIZE, prlimit=late)
    monkeypatch.setattr(restic, "resource", made)
    listed = bytearray()
    with restic.opened(where, vault.get(store.secret_name), store.path) as opened:
        opened.read("snapshots", "--json", most=restic.MOST_LIST, take=listed.extend)
    assert waited
    assert snapshot.encode() in listed
