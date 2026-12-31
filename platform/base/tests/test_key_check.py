"""`rotate_secret_keys --check`: which stored values each key opens, without changing or showing
any of them, and the fingerprint that names a key."""

import ast
import base64
import hashlib
import json
import logging
import traceback
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from allauth.mfa.models import Authenticator
from allauth.mfa.recovery_codes.internal.auth import RecoveryCodes
from allauth.mfa.totp.internal.auth import TOTP
from cryptography.fernet import Fernet
from django.conf import settings as product_settings
from django.core.management import CommandError, call_command
from django.db import InternalError

from base.accounts.models import IdempotencyRecord
from base.tests.invitations_grants_helpers import make_user_without_two_step as make_user
from base.vault import crypto
from base.vault.management.commands import rotate_secret_keys
from base.vault.models import Secret

pytestmark = pytest.mark.django_db

PURPOSES = ("vault", "idempotency", "mfa")
RING = set(product_settings.SHISO_KEYS)  # before the fixture below puts made-up keys there
PLAIN = "plain-value-never-shown-51c7"


def made_up_key(letter: str) -> str:
    return base64.urlsafe_b64encode(letter.encode() * 32).decode()


FIRST = {purpose: made_up_key(letter) for purpose, letter in zip(PURPOSES, "abc", strict=True)}
OLDER = {purpose: made_up_key(letter) for purpose, letter in zip(PURPOSES, "def", strict=True)}
UNKNOWN = made_up_key("x")


@pytest.fixture(autouse=True)
def rings(settings):
    settings.SHISO_KEYS = {purpose: [FIRST[purpose], OLDER[purpose]] for purpose in PURPOSES}


@pytest.fixture(autouse=True)
def empty_vault(db):
    Secret.objects.all().delete()  # a migration makes SHISO's own signing key


def sealed(key: str, name: str = "") -> str:
    """With a name: as the vault stores the secret of that name."""
    head = crypto.SEALED + json.dumps(name) if name else ""
    return Fernet(key).encrypt((head + PLAIN).encode()).decode()


def secret(name: str, ciphertext: str) -> Secret:
    return Secret.objects.create(name=name, ciphertext=ciphertext)


def answer(key: str, payload: str) -> IdempotencyRecord:
    user = make_user(f"answer-{key}")
    return IdempotencyRecord.objects.create(user=user, key=key, request_hash="h", payload=payload)


def sign_in(name: str, **data) -> Authenticator:
    return Authenticator.objects.create(
        user=make_user(name), type=Authenticator.Type.RECOVERY_CODES, data=data
    )


def check() -> tuple[str, CommandError | None]:
    """What the check printed, and the error that ends it (exit code 1) if there was one."""
    out = StringIO()
    try:
        call_command("rotate_secret_keys", "--check", stdout=out, stderr=out)
    except CommandError as error:
        return out.getvalue(), error
    return out.getvalue(), None


def counts(purpose: str, rows: int, first: int, older: int, none: int) -> str:
    return (
        f"{purpose}: {rows} rows, {first} opened by the first key, "
        f"{older} by an older key, {none} by no key\n"
    )


def named(*rows: Secret) -> str:
    """Secrets as the check lists them: SHISO's own are on no screen, so the number says nothing."""
    return ", ".join(f"{row.pk} ({row.name})" for row in rows)


def stored() -> list[Any]:
    return [
        list(m.objects.order_by("pk").values()) for m in (Secret, IdempotencyRecord, Authenticator)
    ]


# What it never shows ---------------------------------------------------------------------------


def test_no_key_and_no_stored_value_is_shown_also_for_a_broken_row(caplog):
    caplog.set_level(logging.DEBUG)
    values = [sealed(FIRST["vault"], "s0"), sealed(OLDER["vault"], "s1"), sealed(UNKNOWN)]
    values += [PLAIN, f"é{PLAIN}"]
    broken = [secret(f"s{number}", value) for number, value in enumerate(values)][2:]
    unreadable = answer("unreadable", PLAIN)
    values += [sealed(UNKNOWN), sealed(FIRST["mfa"])]
    odd = sign_in("odd", secret=values[-2], seed=918273645, migrated_codes=[values[-1], None, 5])
    out, error = check()
    assert error is not None and error.returncode == 1
    assert counts("vault", 5, 1, 1, 3) in out
    assert f"no key opens Secret {named(*broken)}\n" in out
    assert f"no key opens IdempotencyRecord {unreadable.pk}\n" in out
    assert f"no key opens Authenticator {odd.pk}\n" in out
    shown = out + "".join(traceback.format_exception(error)) + caplog.text
    keys = [*FIRST.values(), *OLDER.values(), UNKNOWN]
    for hidden in (*keys, *values, PLAIN, "918273645"):
        assert hidden not in shown


def test_a_fingerprint_holds_no_part_of_the_key_and_differs_by_purpose():
    key = Fernet.generate_key().decode()
    prints = {purpose: crypto.fingerprint(purpose, key) for purpose in PURPOSES}
    assert len(set(prints.values())) == len(PURPOSES)
    parts = {key[start : start + 8] for start in range(len(key) - 7)}
    parts |= {base64.urlsafe_b64decode(key).hex()[start : start + 8] for start in range(57)}
    for shown in prints.values():
        assert not any(part in shown for part in parts)


# What it counts --------------------------------------------------------------------------------


def test_each_row_counts_under_the_key_that_opens_it():
    keys = (FIRST["vault"], FIRST["vault"], OLDER["vault"], UNKNOWN, UNKNOWN)
    secrets = [secret(f"s{n}", sealed(key, f"s{n}")) for n, key in enumerate(keys)]
    bad = {}
    answer("a", sealed(FIRST["idempotency"]))
    answer("b", sealed(OLDER["idempotency"]))
    answer("running", "")
    bad["IdempotencyRecord"] = [answer("c", sealed(UNKNOWN)).pk]
    sign_in("one", seed=sealed(FIRST["mfa"]), used_mask=0)
    sign_in("two", secret=sealed(OLDER["mfa"]))
    bad["Authenticator"] = [sign_in("three", seed=sealed(UNKNOWN)).pk]
    out, error = check()
    assert counts("vault", 5, 2, 1, 2) in out
    assert counts("idempotency", 3, 1, 1, 1) in out
    assert counts("mfa", 3, 1, 1, 1) in out
    assert f"no key opens Secret {named(*secrets[3:])}\n" in out
    for model, numbers in bad.items():
        assert f"no key opens {model} {', '.join(map(str, numbers))}\n" in out
    assert error is not None and error.returncode == 1
    assert str(error) == "4 rows cannot be read; nothing was changed"


def test_rows_that_every_key_of_the_ring_opens_pass():
    secret("one", sealed(FIRST["vault"], "one"))
    secret("two", sealed(OLDER["vault"], "two"))
    out, error = check()
    assert error is None
    assert counts("vault", 2, 1, 1, 0) in out
    assert "no key opens" not in out


def test_empty_tables_pass():
    out, error = check()
    assert error is None
    assert all(counts(purpose, 0, 0, 0, 0) in out for purpose in PURPOSES)


def test_a_sign_in_method_counts_once_by_its_worst_value():
    first, older = sealed(FIRST["mfa"]), sealed(OLDER["mfa"])
    sign_in("older-code", seed=first, migrated_codes=[first, older])
    worst = sign_in("unknown-code", secret=first, seed=older, migrated_codes=[sealed(UNKNOWN)])
    out, error = check()
    assert counts("mfa", 2, 0, 1, 1) in out
    assert f"no key opens Authenticator {worst.pk}\n" in out
    assert error is not None


def test_an_empty_secret_is_a_fault_because_reading_it_fails():
    empty = secret("empty", "")
    secret("one", sealed(FIRST["vault"], "one"))
    out, error = check()
    assert counts("vault", 2, 1, 0, 1) in out
    assert f"no key opens Secret {named(empty)}\n" in out
    assert error is not None and error.returncode == 1


def test_a_secret_that_was_not_encrypted_for_its_name_is_a_fault_because_reading_it_fails():
    secret("right", sealed(FIRST["vault"], "right"))
    copied = secret("mail", sealed(FIRST["vault"], "right"))
    without_name = secret("early", sealed(OLDER["vault"]))
    out, error = check()
    assert counts("vault", 3, 2, 1, 0) in out
    assert f"not encrypted for this name: Secret {named(copied, without_name)}\n" in out
    assert error is not None and str(error) == "2 rows cannot be read; nothing was changed"


# That it reads everything ----------------------------------------------------------------------

# Each file that encrypts or decrypts, with the purposes it names (`seal` and `unseal` are the
# vault's). A new one needs its table, or its sign-in field, in `rotate_secret_keys` first: the
# check and the rotation read only that list.
CIPHERS = {
    "base/accounts/adapters.py": {"mfa"},  # Authenticator.data
    "base/accounts/idempotency.py": {"idempotency"},  # IdempotencyRecord.payload
    "base/vault/crypto.py": {"vault", "Fernet"},  # Secret.ciphertext; `cipher` itself
    "base/vault/management/commands/rotate_secret_keys.py": {"purpose", "vault", "Fernet"},  # each
    "base/vault/migrations/0002_name_inside_ciphertext.py": {"vault"},  # Secret.ciphertext
    "base/vault/services.py": {"vault"},  # Secret.ciphertext
    "server_config/migrations/0002_signing_key.py": {"vault"},  # Secret.ciphertext
    "shiso/settings.py": {"Fernet"},  # looks whether each key is one
}


def test_the_check_reads_every_purpose_of_the_key_ring():
    read = {purpose for purpose, _, _ in rotate_secret_keys._stored_values()}
    assert read == RING == set(PURPOSES)


def test_nothing_else_is_encrypted_than_what_the_check_reads():
    root = Path(product_settings.BASE_DIR)
    found: dict[str, set[str]] = {}
    for path in root.rglob("*.py"):
        if "tests" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            function = ast.unparse(node.func).split(".")[-1]
            if function in ("Fernet", "MultiFernet"):  # with a key of its own, past `cipher`
                found.setdefault(path.relative_to(root).as_posix(), set()).add("Fernet")
            if function in ("cipher", "seal", "unseal"):
                purpose = ast.unparse(node.args[0]).strip("'") if function == "cipher" else "vault"
                found.setdefault(path.relative_to(root).as_posix(), set()).add(purpose)
    assert found == CIPHERS


def test_the_check_reads_every_field_a_sign_in_method_encrypts():
    user = make_user("enrolled")
    TOTP.activate(user, "JBSWY3DPEHPK3PXP")
    RecoveryCodes.activate(user)
    ring = [Fernet(FIRST["mfa"])]
    encrypted = {
        field
        for method in Authenticator.objects.all()
        for field, value in method.data.items()
        if rotate_secret_keys._opened_by(ring, value) == 0
    }
    assert encrypted == {"secret", "seed"}
    assert encrypted < set(rotate_secret_keys.MFA_FIELDS)


# What it leaves alone --------------------------------------------------------------------------


def test_the_check_writes_nothing_and_the_database_would_refuse_it(monkeypatch):
    secret("one", sealed(OLDER["vault"], "one"))
    answer("a", sealed(OLDER["idempotency"]))
    sign_in("person", seed=sealed(OLDER["mfa"]))
    before = stored()
    out, error = check()
    assert error is None
    assert all(counts(purpose, 1, 0, 1, 0) in out for purpose in PURPOSES)
    assert stored() == before
    with monkeypatch.context() as patch:
        patch.setattr(rotate_secret_keys, "fingerprint", lambda *_: secret("written", "x"))
        with pytest.raises(InternalError, match="read-only transaction"):
            check()
    assert stored() == before
    secret("after", sealed(FIRST["vault"], "after"))  # the caller's own transaction can still write


# Together with the rotation --------------------------------------------------------------------


def test_after_a_rotation_every_row_counts_under_the_first_key():
    secret("one", sealed(OLDER["vault"], "one"))
    answer("a", sealed(OLDER["idempotency"]))
    sign_in("person", secret=sealed(OLDER["mfa"]), migrated_codes=[sealed(OLDER["mfa"])] * 2)
    call_command("rotate_secret_keys", stdout=StringIO())
    out, error = check()
    assert error is None
    assert all(counts(purpose, 1, 1, 0, 0) in out for purpose in PURPOSES)


def test_the_check_and_the_rotation_both_skip_empty_values():
    empty = sign_in("nothing", secret="", migrated_codes=[])
    mixed = sign_in("mixed", seed=sealed(OLDER["mfa"]), migrated_codes=["", sealed(OLDER["mfa"])])
    out, error = check()
    assert error is None
    assert counts("mfa", 1, 0, 1, 0) in out
    call_command("rotate_secret_keys", stdout=StringIO())
    empty.refresh_from_db()
    mixed.refresh_from_db()
    assert empty.data == {"secret": "", "migrated_codes": []}
    assert mixed.data["migrated_codes"][0] == ""
    assert counts("mfa", 1, 1, 0, 0) in check()[0]


# The fingerprints ------------------------------------------------------------------------------


def test_a_fingerprint_is_made_from_the_purpose_and_the_key_only(settings):
    # Written out on purpose: backups keep fingerprints, so the way they are made cannot change.
    expected = hashlib.sha256(f"vault:{FIRST['vault']}".encode()).hexdigest()[:16]
    assert crypto.fingerprint("vault", FIRST["vault"]) == expected
    settings.SECRET_KEY = "another-made-up-session-key"
    assert crypto.fingerprint("vault", FIRST["vault"]) == expected


def test_the_check_prints_the_fingerprint_of_every_key_in_ring_order(settings):
    def printed(purpose: str, ring: list[str]) -> str:
        lines = [f"  key {n}: {crypto.fingerprint(purpose, k)}\n" for n, k in enumerate(ring, 1)]
        return counts(purpose, 0, 0, 0, 0) + "".join(lines)

    out, _ = check()
    assert all(printed(p, [FIRST[p], OLDER[p]]) in out for p in PURPOSES)
    settings.SHISO_KEYS = {p: [OLDER[p], FIRST[p]] for p in PURPOSES}
    out, _ = check()
    assert all(printed(p, [OLDER[p], FIRST[p]]) in out for p in PURPOSES)
