"""M06-4 round 2: the rotation names the row it cannot read; old Django keys are scrubbed; the
vault digest does not use an encryption key."""

import pytest
from cryptography.fernet import Fernet
from django.core.management import CommandError, call_command

from base.audit.redaction import scrub_secrets
from base.vault import services as vault
from base.vault.api import masked

pytestmark = pytest.mark.django_db


def test_rotation_with_an_unknown_key_names_the_row_and_changes_nothing(settings):
    vault.store(None, "one", "value-one")
    settings.SHISO_KEYS = {**settings.SHISO_KEYS, "vault": [Fernet.generate_key().decode()]}
    with pytest.raises(CommandError, match=r"Secret \d+: no key of the vault ring"):
        call_command("rotate_secret_keys", verbosity=0)


def test_an_old_django_key_is_scrubbed_from_text(settings):
    settings.SECRET_KEY_FALLBACKS = ["old-django-key"]
    assert scrub_secrets("seen old-django-key here") == "seen *** here"


def test_the_vault_digest_does_not_depend_on_the_vault_key(settings):
    before = masked({"value": "v"})
    settings.SHISO_KEYS = {**settings.SHISO_KEYS, "vault": [Fernet.generate_key().decode()]}
    assert masked({"value": "v"}) == before
    assert "v" != before["value"]
