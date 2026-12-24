"""The recovery key: which one counts, and the password that has to be the same for ever."""

import logging
import shutil
import subprocess
from typing import Any

import pytest
from cryptography.fernet import Fernet

from base.audit.redaction import ScrubFilter
from base.backup_storage import keys
from base.backup_storage.models import Destination, RecoveryKey
from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from base.vault.crypto import fingerprint

KEY = "c2hpc28tZG9jdW1lbnRlZC1leGFtcGxlLWtleS0wMDE="  # of nobody
PATH = "shiso-6f1c2d3e-0000-4000-8000-000000000001/k3f9a2c1/e41/9b0c1d2e3f405162/2026-12"
# Never change these two: a password that comes out otherwise opens no backup that exists.
STORE = "6776f1f265284b37877cfc12a7d938215df65559114ce55b5899a3e3797a1239"
ARCHIVE = "1cb6797b111dcafda05eb5a8162040ffb39cec29f0c78592d08a151fa7f36054"


def test_the_password_of_a_path_never_changes() -> None:
    assert keys.password(KEY, keys.STORE, PATH) == STORE
    assert keys.password(KEY, keys.ARCHIVE, PATH) == ARCHIVE


def test_openssl_calculates_the_same_password_without_shiso() -> None:
    program = shutil.which("openssl")
    assert program
    done = subprocess.run(  # noqa: S603
        [
            program, "kdf", "-keylen", "32", "-kdfopt", "digest:SHA256", "-kdfopt", f"key:{KEY}",
            "-kdfopt", f"info:shiso-store-v1:{PATH}", "HKDF",
        ],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    assert done.stdout.strip().replace(":", "").lower() == STORE


@pytest.mark.django_db
def test_no_two_stores_have_one_path_or_password() -> None:
    from base.tenancy.models import PartnerInstallation

    installation = PartnerInstallation.objects.get().pk
    one, two = (
        Destination.objects.create(name=n, kind="s3", folder=f)
        for n, f in (("1", ""), ("2", "shiso-x/"))
    )
    paths = {
        keys.store_path(where, environment, key, period)
        for where in (one, two) for environment in (4, 41) for key in ("a", "b")
        for period in ("2026-12", keys.ALWAYS)
    }  # fmt: skip
    assert len({keys.password(KEY, keys.STORE, path) for path in paths}) == 16
    path = keys.store_path(two, 41, "a", "2026-12")
    assert path == f"shiso-{installation}/{two.code}/e41/a/2026-12"
    assert keys.in_folder(two, path) == f"shiso-x/{path}" and keys.in_folder(one, path) == path


@pytest.mark.django_db
def test_which_key_counts_for_a_new_store(settings: Any) -> None:
    ensure_roles()
    boss = make_admin("boss")
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    first, second = fingerprint("recovery", old), fingerprint("recovery", new)

    def counts() -> str | None:
        found = keys.key_for_new_store()
        return found.fingerprint if found else None

    settings.SHISO_RECOVERY_KEYS = []
    with pytest.raises(keys.NoRecoveryKey):
        keys.write_fingerprints()
    assert counts() is None
    settings.SHISO_RECOVERY_KEYS = [old]
    keys.write_fingerprints()
    assert counts() == first  # the first backup need not wait for the kit
    keys.confirm(RecoveryKey.objects.get(), boss)
    settings.SHISO_RECOVERY_KEYS = [new, old]
    keys.write_fingerprints()
    assert counts() == first  # the new kit is not confirmed yet
    assert keys.recovery_key(first) == old
    keys.confirm(RecoveryKey.objects.get(fingerprint=second), boss)
    assert counts() == second
    settings.SHISO_RECOVERY_KEYS = [new]
    keys.write_fingerprints()
    assert RecoveryKey.objects.get(fingerprint=first).position is None
    with pytest.raises(keys.NoRecoveryKey):
        keys.recovery_key(first)


def test_a_key_stays_while_a_module_needs_it(monkeypatch: Any) -> None:
    monkeypatch.setattr(keys, "_NEEDS", [])
    keys.register_need(lambda: ["a", "b"])
    keys.register_need(lambda: ["b", "c"])
    assert keys.still_needed() == {"a", "b", "c"}


def test_each_key_of_the_list_is_cut_from_every_text(settings: Any) -> None:
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    settings.SHISO_RECOVERY_KEYS = [new, old]
    for key in (old, new):
        line = logging.LogRecord("x", 40, "x", 1, "saw %s", (key,), None)
        assert ScrubFilter().filter(line).getMessage() == "saw ***"
