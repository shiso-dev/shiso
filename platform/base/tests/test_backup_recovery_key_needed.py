"""A recovery key that kept backups need does not leave the list unnoticed."""

from typing import Any

import pytest
from cryptography.fernet import Fernet

from base.backup_storage import keys
from base.backup_storage.models import RecoveryKey
from base.vault.crypto import fingerprint


@pytest.mark.django_db
def test_a_key_that_is_still_needed_cannot_leave(settings: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(keys, "_NEEDS", [])
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    needed = fingerprint("recovery", old)
    settings.SHISO_RECOVERY_KEYS = [old]
    keys.write_fingerprints()
    keys.register_need(lambda: [needed])
    settings.SHISO_RECOVERY_KEYS = [new]
    with pytest.raises(keys.NoRecoveryKey, match=needed) as said:
        keys.write_fingerprints()
    assert old not in str(said.value)
    assert list(RecoveryKey.objects.values_list("fingerprint", "position")) == [(needed, 0)]
    settings.SHISO_RECOVERY_KEYS = [new, old]
    keys.write_fingerprints()  # behind the new one it may stay
    assert RecoveryKey.objects.get(fingerprint=needed).position == 1
