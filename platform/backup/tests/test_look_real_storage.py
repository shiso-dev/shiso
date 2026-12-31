"""A look with the real restic and a real storage server (the CI job `storage`, after restic is
there). Elsewhere these tests are skipped; where `SHISO_NEEDS_STORAGE` is set, they fail."""

import hashlib
import json
import os
import platform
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
from fleet.agents import tools

from .backup_helpers import NAME
from .look_helpers import MANIFEST, look, sum_of
from .test_destination_test import destination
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
RESTIC = os.environ.get("SHISO_TEST_RESTIC", "")


def installed(tmp_path: Path, settings: Any) -> None:
    """The real program, as SHISO keeps it after its download."""
    settings.MEDIA_ROOT = str(tmp_path / "filestore")
    settings.SHISO_AGENT_DIST_DIR = tmp_path / "dist"
    (tmp_path / "dist").mkdir()
    tools.folder().mkdir(parents=True)
    content = Path(RESTIC).read_bytes()
    sha = hashlib.sha256(content).hexdigest()
    (tools.folder() / sha).write_bytes(content)
    (tools.folder() / sha).chmod(tools.MODE)
    arch = {"x86_64": "amd64", "aarch64": "arm64"}[platform.machine()]
    entry = {"sha256": sha, "size": len(content), "version": "0.20.0"}
    files = {f"restic-linux-{arch}": entry}
    (tmp_path / "dist" / "manifest.json").write_text(json.dumps({"files": files}))


def put(tmp_path: Path, path: str, password: str, env: int) -> str:
    """A store with one backup, as the job on a server makes it; its snapshot's number."""
    key, _, secret = LOGIN.partition(":")
    environment = {
        "HOME": str(tmp_path), "RESTIC_PASSWORD": password, "AWS_ACCESS_KEY_ID": key,
        "AWS_SECRET_ACCESS_KEY": secret, "AWS_DEFAULT_REGION": "us-east-1",
    }  # fmt: skip
    folder = tmp_path / "made" / NAME
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "manifest.json").write_text(MANIFEST)
    address = f"s3:http://{SERVER}/plain/{quote(path, safe='/')}"

    def run(*words: str) -> str:
        argv = [RESTIC, "-r", address, "-o", "s3.bucket-lookup=path", "--no-cache", *words]
        done = subprocess.run(  # noqa: S603
            argv, env=environment, capture_output=True, text=True, check=True
        )
        return done.stdout

    run("init")
    said = run("backup", "--json", "--host", f"e{env}", "--tag", NAME, str(folder))
    return str(json.loads(said.strip().splitlines()[-1])["snapshot_id"])


@pytest.mark.parametrize(
    ("case", "why", "error"),
    [
        ("as sent", "", ""),
        ("another password", "wrong_key", ""),
        ("a refused login", "login", ""),
        ("no such snapshot", "", "not_in_storage"),
        ("no store", "", "not_in_storage"),
    ],
)
def test_a_real_look(
    admin: Any,
    server: Any,
    tmp_path: Path,
    settings: Any,
    monkeypatch: Any,
    case: str,
    why: str,
    error: str,
) -> None:
    needs(RESTIC and SERVER, "restic and a storage server are not here")
    installed(tmp_path, settings)
    pem = certificate(tmp_path, HOST)
    leads_to(monkeypatch, pem, with_tls(pem, SERVER))
    key, _, secret = LOGIN.partition(":")
    where = destination(
        server.env.client, bucket="plain", folder="odoo#1 50% off", access_key_id=key,
        region="us-east-1", endpoint=f"https://{HOST}",
    )  # fmt: skip
    where.set_secret("not-the-secret" if case == "a refused login" else secret, None)
    backup = backed_up(admin, server)
    Backup.objects.filter(pk=backup.pk).update(manifest_sha256=sum_of(MANIFEST))
    BackupCopy.objects.all().delete()
    made = stores.store_for(server.env, where)
    assert made is not None
    stores.make_passwords()
    store = Repository.objects.get(pk=made.pk)
    password = vault.get(store.secret_name)
    snapshot = "f" * 64
    if case != "no store":
        other = keys.password("another", keys.STORE, store.path)
        used = other if case == "another password" else password
        made_as = put(tmp_path, keys.in_folder(where, store.path), used, server.env.pk)
        snapshot = snapshot if case == "no such snapshot" else made_as
    copy = BackupCopy.objects.create(
        backup=backup, destination=where, repository=store, state="stored", snapshot=snapshot,
        checked_at=timezone.now(),
    )  # fmt: skip
    look()
    copy.refresh_from_db()
    assert (copy.unseen_why, copy.error) == (why, error)
    assert (copy.seen_at is not None) is (case == "as sent")
