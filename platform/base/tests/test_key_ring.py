"""SEC-11: one key ring. Phone-app secrets rotate with the others; the Django key has fallbacks."""

import pytest
from allauth.mfa.adapter import get_adapter
from allauth.mfa.models import Authenticator
from cryptography.fernet import Fernet, InvalidToken
from django.core.management import call_command

from base.tests.authority_helpers import users as users  # noqa: F401
from base.tests.authority_helpers import world as world  # noqa: F401

pytestmark = pytest.mark.django_db


def test_rotation_re_encrypts_phone_app_secrets_and_the_old_key_stops_working(users, settings):  # noqa: F811
    old, new = settings.SHISO_KEYS["mfa"][0], Fernet.generate_key().decode()
    adapter = get_adapter()
    totp, _ = Authenticator.objects.update_or_create(
        user=users["admin"],
        type=Authenticator.Type.TOTP,
        defaults={"data": {"secret": adapter.encrypt("S3")}},
    )
    codes, _ = Authenticator.objects.update_or_create(
        user=users["admin"],
        type=Authenticator.Type.RECOVERY_CODES,
        defaults={"data": {"seed": adapter.encrypt("seed"), "used_mask": 0}},
    )
    settings.SHISO_KEYS = {**settings.SHISO_KEYS, "mfa": [new, old]}
    call_command("rotate_secret_keys", verbosity=0)
    settings.SHISO_KEYS = {**settings.SHISO_KEYS, "mfa": [new]}
    totp.refresh_from_db()
    codes.refresh_from_db()
    assert adapter.decrypt(totp.data["secret"]) == "S3"
    assert adapter.decrypt(codes.data["seed"]) == "seed"
    assert codes.data["used_mask"] == 0
    with pytest.raises(InvalidToken):
        Fernet(old).decrypt(totp.data["secret"].encode())


def test_django_key_fallbacks_come_from_the_environment(run_python):
    proc = run_python(
        "from django.conf import settings as s; print(s.SECRET_KEY_FALLBACKS)",
        SHISO_SECRET_KEY_FALLBACKS="older-one, older-two",
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "['older-one', 'older-two']"
