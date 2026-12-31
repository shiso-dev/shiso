"""The locks of a store that the real restic made on a real storage server (the CI job `storage`).
Elsewhere these tests are skipped; where `SHISO_NEEDS_STORAGE` is set, they fail."""

import json
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from django.utils import timezone

from backup import stores
from backup.models import Backup, BackupCopy, Repository
from base.backup_storage import keys
from base.tests.backup_storage_helpers import NAME as HOST
from base.tests.backup_storage_helpers import certificate, needs
from base.tests.test_backup_real_storage import LOGIN, SERVER, leads_to, with_tls
from base.vault import services as vault

from .backup_helpers import NAME
from .look_helpers import MANIFEST, look, sum_of
from .test_destination_test import destination
from .test_look_real_storage import RESTIC, installed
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

pytestmark = pytest.mark.django_db
__all__ = [
    "_roles", "admin", "names", "no_waiting", "one_connection", "recovery_key", "server", "world",
]  # fixtures  # fmt: skip


def put(tmp_path: Path, bucket: str, path: str, password: str, env: int) -> str:
    """A store with one backup, as the job on a server makes it; its snapshot's number."""
    key, _, secret = LOGIN.partition(":")
    environment = {
        "HOME": str(tmp_path), "RESTIC_PASSWORD": password, "AWS_ACCESS_KEY_ID": key,
        "AWS_SECRET_ACCESS_KEY": secret, "AWS_DEFAULT_REGION": "us-east-1",
    }  # fmt: skip
    folder = tmp_path / "made" / NAME
    folder.mkdir(parents=True)
    (folder / "manifest.json").write_text(MANIFEST)
    address = f"s3:http://{SERVER}/{bucket}/{quote(path, safe='/')}"

    def run(*words: str) -> str:
        argv = [RESTIC, "-r", address, "-o", "s3.bucket-lookup=path", "--no-cache", *words]
        done = subprocess.run(  # noqa: S603
            argv, env=environment, capture_output=True, text=True, check=True
        )
        return done.stdout

    run("init")
    said = run("backup", "--json", "--host", f"e{env}", "--tag", NAME, str(folder))
    return str(json.loads(said.strip().splitlines()[-1])["snapshot_id"])


@pytest.mark.parametrize(("bucket", "why"), [("compliance", ""), ("governance", "not_locked")])
def test_the_locks_of_a_real_store(
    admin: Any,  # noqa: F811
    server: Any,  # noqa: F811
    tmp_path: Path,
    settings: Any,
    monkeypatch: Any,
    bucket: str,
    why: str,
) -> None:
    needs(RESTIC and SERVER, "restic and a storage server are not here")
    installed(tmp_path, settings)
    pem = certificate(tmp_path, HOST)
    leads_to(monkeypatch, pem, with_tls(pem, SERVER))
    key, _, secret = LOGIN.partition(":")
    where = destination(
        server.env.client, bucket=bucket, access_key_id=key, region="us-east-1",
        endpoint=f"https://{HOST}", protection="unchangeable",
        protection_seen_at=timezone.now(),
    )  # fmt: skip
    where.set_secret(secret, None)
    backup = backed_up(admin, server)
    Backup.objects.filter(pk=backup.pk).update(manifest_sha256=sum_of(MANIFEST))
    BackupCopy.objects.all().delete()
    made = stores.store_for(server.env, where)
    assert made is not None and made.period != "all"
    stores.make_passwords()
    store = Repository.objects.get(pk=made.pk)
    snapshot = put(
        tmp_path, bucket, keys.in_folder(where, store.path), vault.get(store.secret_name),
        server.env.pk,
    )  # fmt: skip
    copy = BackupCopy.objects.create(
        backup=backup, destination=where, repository=store, state="stored", snapshot=snapshot,
        checked_at=timezone.now(),
    )  # fmt: skip
    look()
    copy.refresh_from_db()
    assert why or copy.seen_at is not None
    assert (copy.unseen_why, copy.counts) == (why, not why)
