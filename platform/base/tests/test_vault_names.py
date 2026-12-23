"""A stored secret belongs to its name: `vault.get` gives a value only when it was encrypted for
the name that is asked for. The migration that ties the secrets of an earlier release."""

import json
import logging
import traceback
from importlib import import_module

import pytest
from cryptography.fernet import Fernet, InvalidToken
from django.apps import apps
from django.core.management import call_command
from django.db import connection

from base.mail_server.models import MailServer
from base.vault import services as vault
from base.vault.crypto import cipher
from base.vault.models import Secret

pytestmark = pytest.mark.django_db

VALUE = "made-up-value-7d1e"
OTHER = "made-up-value-c04b"
KEY = "shiso:some_module.key"


@pytest.fixture(autouse=True)
def empty_vault(db):
    Secret.objects.all().delete()  # a migration makes SHISO's own signing key


def ciphertext(name: str) -> str:
    return Secret.objects.get(name=name).ciphertext


def copy_text(source: str, target: str) -> None:
    """What somebody who can write in the table, and has no key, can do."""
    Secret.objects.filter(name=target).update(ciphertext=ciphertext(source))


def stored_before(name: str, value: str) -> Secret:
    """A row as an earlier release wrote it: the value alone."""
    text = cipher("vault").encrypt(value.encode()).decode()
    return Secret.objects.create(name=name, ciphertext=text)


# --- what is refused --------------------------------------------------------------------------


def test_the_encrypted_text_of_one_secret_in_the_row_of_another_is_refused():
    vault.store(None, KEY, VALUE)
    vault.store(None, "smtp.password", OTHER)
    copy_text(KEY, "smtp.password")
    with pytest.raises(InvalidToken):
        vault.get("smtp.password")
    assert vault.get(KEY) == VALUE


def test_a_row_that_is_given_another_name_is_refused():
    vault.store(None, KEY, VALUE)
    Secret.objects.filter(name=KEY).update(name="smtp.password")
    with pytest.raises(InvalidToken):
        vault.get("smtp.password")


def test_a_mail_server_does_not_read_another_secret_as_its_password():
    server = MailServer.objects.create(
        name="Mail", host="mail.example.com", from_address="shiso@example.com"
    )
    server.set_password(OTHER)
    vault.store(None, KEY, VALUE)
    copy_text(KEY, server.secret_name)
    with pytest.raises(InvalidToken):
        server.read_password()


def test_a_value_that_carries_no_name_is_refused():
    stored_before("smtp.password", VALUE)
    with pytest.raises(InvalidToken):
        vault.get("smtp.password")


def test_the_refusal_shows_neither_the_value_nor_the_other_name(caplog):
    caplog.set_level(logging.DEBUG)
    vault.store(None, KEY, VALUE)
    vault.store(None, "smtp.password", OTHER)
    copy_text(KEY, "smtp.password")
    with pytest.raises(InvalidToken) as refused:
        vault.get("smtp.password")
    error: BaseException | None = refused.value
    assert "smtp.password" in str(error)
    shown = "".join(traceback.format_exception(refused.value)) + caplog.text
    while error is not None:  # also what an error reporter reads: the chain, and each frame
        shown += repr(vars(error)) + repr(error)
        frame = error.__traceback__
        while frame is not None:
            if "vault" in frame.tb_frame.f_globals.get("__name__", "").split("."):
                shown += repr(frame.tb_frame.f_locals)
            frame = frame.tb_next
        error = error.__context__
    assert VALUE not in shown and OTHER not in shown and KEY not in shown


# --- what still works -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        "",
        "\n",
        "two\nlines",
        '"smtp.password"',
        '"smtp.password"\n',
        "shiso-secret-v1\n",
        '{"a": "b"}',
        "pässwörd ✓",
    ],
)
def test_every_value_comes_back_as_it_was_stored(value):
    vault.store(None, "smtp.password", value)
    assert vault.get("smtp.password") == value


@pytest.mark.parametrize("name", ["a", "a.b", 'a"b', "a\n", "ä", "shiso:a"])
def test_a_name_that_continues_another_is_another_name(name):
    vault.store(None, name, VALUE)
    vault.store(None, name + "x", OTHER)
    assert (vault.get(name), vault.get(name + "x")) == (VALUE, OTHER)
    copy_text(name + "x", name)
    with pytest.raises(InvalidToken):
        vault.get(name)


def test_a_rotation_keeps_the_name_in_what_is_encrypted(settings):
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    settings.SHISO_KEYS = {**settings.SHISO_KEYS, "vault": [old]}
    vault.store(None, KEY, VALUE)
    vault.store(None, "smtp.password", OTHER)
    copy_text(KEY, "smtp.password")
    settings.SHISO_KEYS = {**settings.SHISO_KEYS, "vault": [new, old]}
    call_command("rotate_secret_keys", verbosity=0)
    settings.SHISO_KEYS = {**settings.SHISO_KEYS, "vault": [new]}
    assert vault.get(KEY) == VALUE
    with pytest.raises(InvalidToken):
        vault.get("smtp.password")


# --- the secrets of an earlier release --------------------------------------------------------


def migrate(direction: str) -> None:
    module = import_module("base.vault.migrations.0002_name_inside_ciphertext")
    with connection.schema_editor() as editor:
        getattr(module, direction)(apps, editor)


def test_the_upgrade_ties_every_stored_secret_to_its_name():
    values = {"smtp.password": VALUE, KEY: OTHER, "empty": "", "json": json.dumps(["json", "x"])}
    for name, value in values.items():
        stored_before(name, value)
    written = dict(Secret.objects.values_list("name", "updated_at"))
    migrate("tie")
    assert {name: vault.get(name) for name in values} == values
    assert dict(Secret.objects.values_list("name", "updated_at")) == written
    copy_text(KEY, "smtp.password")
    with pytest.raises(InvalidToken):
        vault.get("smtp.password")


def test_the_upgrade_leaves_what_is_tied_already():
    vault.store(None, KEY, VALUE)
    before = ciphertext(KEY)
    migrate("tie")
    assert ciphertext(KEY) == before


@pytest.mark.parametrize("steps", [("tie",), ("untie", "tie")])
def test_running_the_upgrade_again_never_ties_a_text_to_another_name(steps):
    vault.store(None, KEY, VALUE)
    vault.store(None, "smtp.password", OTHER)
    copy_text(KEY, "smtp.password")
    for step in steps:
        migrate(step)
    with pytest.raises(InvalidToken):
        vault.get("smtp.password")
    assert vault.get(KEY) == VALUE


def test_going_back_gives_the_form_the_earlier_release_reads():
    vault.store(None, "smtp.password", VALUE)
    untied = stored_before("older", OTHER).ciphertext
    migrate("untie")
    assert cipher("vault").decrypt(ciphertext("smtp.password")).decode() == VALUE
    assert ciphertext("older") == untied
    migrate("tie")
    assert (vault.get("smtp.password"), vault.get("older")) == (VALUE, OTHER)


def test_a_secret_no_key_opens_is_named_and_left_and_can_be_tied_when_its_key_is_back(
    settings, capsys
):
    """A lost key must not keep SHISO from being upgraded; a forgotten one must not cost a value."""
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    settings.SHISO_KEYS = {**settings.SHISO_KEYS, "vault": [old]}
    unread = stored_before("unread", OTHER)
    settings.SHISO_KEYS = {**settings.SHISO_KEYS, "vault": [new]}
    stored_before("smtp.password", VALUE)
    broken = Secret.objects.create(name="broken", ciphertext="")
    migrate("tie")
    printed = capsys.readouterr().out
    assert vault.get("smtp.password") == VALUE
    assert ciphertext("unread") == unread.ciphertext
    assert f"{broken.pk}" in printed and f"{unread.pk}" in printed
    for hidden in (VALUE, OTHER, old, new, unread.ciphertext):
        assert hidden not in printed

    settings.SHISO_KEYS = {**settings.SHISO_KEYS, "vault": [new, old]}
    migrate("untie")
    migrate("tie")
    assert (vault.get("smtp.password"), vault.get("unread")) == (VALUE, OTHER)
