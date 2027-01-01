"""The key SHISO signs orders with: tied to its name on new and upgraded installations, and made
again by `replace_signing_key`. No assertion here compares a private key in the open: a failing test
would print it."""

import base64
import json
import logging
from importlib import import_module
from io import StringIO
from typing import Any

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from django.apps import apps
from django.core import serializers
from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from base.audit import services as audit
from base.audit.models import AuditEvent
from base.vault import services as vault
from base.vault.crypto import cipher
from base.vault.models import Secret
from server_config import services
from server_config.tests.test_statement import make_environment, order

pytestmark = pytest.mark.django_db

REPLACED = "server_config.signing_key_replaced"


def run_migration(name: str, function: str) -> None:
    with connection.schema_editor() as editor:
        getattr(import_module(name), function)(apps, editor)


def make_key() -> None:
    run_migration("server_config.migrations.0002_signing_key", "make_key")


def tie_key() -> None:
    run_migration("server_config.migrations.0003_signing_key_name", "tie_key")


def tie_all() -> None:
    run_migration("base.vault.migrations.0002_name_inside_ciphertext", "tie")


@pytest.fixture(autouse=True)
def installed(db):
    """The key the migrations made; a test that emptied the tables may have run before this one."""
    if not Secret.objects.filter(name=services.KEY_NAME).exists():
        make_key()
        tie_key()


def new_ring(settings: Any, *keys: str) -> str:
    """The vault with a new first key, followed by `keys`."""
    key = Fernet.generate_key().decode()
    settings.SHISO_KEYS = {**settings.SHISO_KEYS, "vault": [key, *keys]}
    return key


def stored_key() -> Secret:
    return Secret.objects.get(name=services.KEY_NAME)


# --- new and upgraded installations -----------------------------------------------------------


def test_a_new_installation_can_read_its_key():
    """The migrations run again, in the order Django chose."""
    executor = MigrationExecutor(connection)
    now = executor.loader.graph.leaf_nodes()
    executor.migrate([("server_config", "0001_last_number"), ("vault", "0001_initial")])
    assert not Secret.objects.filter(name=services.KEY_NAME).exists()
    MigrationExecutor(connection).migrate(now)
    assert len(base64.b64decode(services.public_key())) == 32


@pytest.mark.parametrize("steps", [(make_key, tie_all, tie_key), (tie_all, make_key, tie_key)])
def test_the_key_can_be_read_whichever_module_is_migrated_first(steps):
    Secret.objects.all().delete()
    for step in steps:
        step()
    assert len(base64.b64decode(services.public_key())) == 32


def test_the_upgrade_keeps_the_key_that_servers_know():
    Secret.objects.all().delete()
    make_key()
    seed = cipher("vault").decrypt(stored_key().ciphertext).decode()
    with pytest.raises(InvalidToken):
        services.public_key()
    tie_all()
    tie_key()
    same = vault.get(services.KEY_NAME) == seed
    assert same, "another key"
    before = stored_key().ciphertext
    tie_key()
    unchanged = stored_key().ciphertext == before
    assert unchanged, "a tied key was written again"


def test_migrate_upgrades_an_installation_of_the_earlier_release():
    public = services.public_key()
    executor = MigrationExecutor(connection)
    now = executor.loader.graph.leaf_nodes()
    executor.migrate([("vault", "0001_initial"), ("server_config", "0002_signing_key")])
    with pytest.raises(InvalidToken):
        services.public_key()
    executor = MigrationExecutor(connection)
    planned = [f"{m.app_label}.{m.name}" for m, _ in executor.migration_plan(now)]
    assert planned == [
        "vault.0002_name_inside_ciphertext",
        "vault.0003_longer_names",
        "mail_server.0003_password_reserved_name",
        "mail_server.0004_outgoingmail_attempted_at",
        "mail.0003_notification_mail",
        "mail.0004_service_account_history",
        "mail_server.0005_outgoingmail_caused_by",
        "monitoring.0013_secrets_reserved_names",
        "monitoring.0014_alter_alertmute_alertmute_user_environment_uniq_and_more",
        "monitoring.0015_take_over_incidents",
        "server_config.0003_signing_key_name",
        "server_config.0004_last_number_of_a_server",
        "server_config.0005_environmentsetup",
        "server_config.0006_signedorder",
    ]
    executor.migrate(now)
    assert services.public_key() == public


def test_the_upgrade_goes_on_without_a_key_or_with_one_nobody_can_read(settings):
    lost = stored_key().ciphertext
    new_ring(settings)
    tie_key()
    unchanged = stored_key().ciphertext == lost
    assert unchanged, "a key that cannot be read was changed"
    Secret.objects.all().delete()
    tie_key()
    assert not Secret.objects.exists()


def test_the_migration_that_made_the_key_stays_as_it_was_released():
    """It has run on installed databases; another dependency would stop `migrate` there."""
    made = import_module("server_config.migrations.0002_signing_key").Migration
    assert made.dependencies == [("server_config", "0001_last_number"), ("vault", "0001_initial")]
    tied = import_module("server_config.migrations.0003_signing_key_name").Migration
    assert ("vault", "0002_name_inside_ciphertext") in tied.dependencies


# --- a new key --------------------------------------------------------------------------------


def replace_key() -> str:
    out = StringIO()
    call_command("replace_signing_key", stdout=out, stderr=out)
    return out.getvalue()


def test_the_command_puts_a_new_key_in_the_place_of_the_old_one():
    make_environment(41)
    row, old = stored_key(), services.public_key()
    old_order = services.sign(order())
    printed = replace_key()
    public = services.public_key()
    assert public != old
    assert stored_key().pk == row.pk
    assert public in printed and old not in printed
    assert f"sudo shiso-agent job allow server --approval-key {public}\n" in printed
    signed = services.sign(order())
    verify = Ed25519PublicKey.from_public_bytes(base64.b64decode(public)).verify
    verify(base64.b64decode(signed.signature), services.PREFIX + signed.text.encode())
    with pytest.raises(InvalidSignature):
        verify(base64.b64decode(old_order.signature), services.PREFIX + old_order.text.encode())


def test_one_audit_row_shows_the_public_half_and_nothing_shows_the_private_one(caplog):
    with caplog.at_level(logging.DEBUG):
        old_seed, old_text = vault.get(services.KEY_NAME), stored_key().ciphertext
        printed = replace_key()
    (row,) = AuditEvent.objects.filter(action=REPLACED)
    assert row.detail == {"public_key": services.public_key()}
    assert (row.actor_id, row.target_id) == (None, str(stored_key().pk))
    rows = serializers.serialize("json", AuditEvent.objects.all())
    seen = [printed, caplog.text, rows, json.dumps(row.detail)]
    hidden = [old_text, stored_key().ciphertext]
    for seed in (old_seed, vault.get(services.KEY_NAME)):
        hidden += [seed, base64.b64decode(seed).hex(), repr(base64.b64decode(seed))]
    shown = sum(secret in text for secret in hidden for text in seen)
    assert shown == 0


def test_a_new_key_is_made_when_the_key_of_the_vault_was_lost(settings):
    new_ring(settings)
    with pytest.raises(InvalidToken):
        services.public_key()
    replace_key()
    assert len(base64.b64decode(services.public_key())) == 32
    first = new_ring(settings, settings.SHISO_KEYS["vault"][0])
    call_command("rotate_secret_keys", stdout=StringIO())
    settings.SHISO_KEYS = {**settings.SHISO_KEYS, "vault": [first]}
    assert len(base64.b64decode(services.public_key())) == 32
    call_command("rotate_secret_keys", "--check", stdout=StringIO())


def test_a_key_that_is_gone_is_made_again():
    Secret.objects.all().delete()
    printed = replace_key()
    assert services.public_key() in printed
    assert stored_key().description


def test_the_old_key_stays_when_the_audit_row_cannot_be_written(monkeypatch):
    before = services.public_key()

    record = audit.record

    def refuse(actor: Any, action: str, *args: Any, **kwargs: Any) -> Any:
        if action == REPLACED:
            raise RuntimeError("no audit row")
        return record(actor, action, *args, **kwargs)

    monkeypatch.setattr(audit, "record", refuse)
    with pytest.raises(RuntimeError):
        replace_key()
    assert services.public_key() == before
