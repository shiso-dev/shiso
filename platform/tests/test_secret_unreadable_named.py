"""A secret that no key opens is on no screen when it is SHISO's own, so the upgrade prints its
name beside its number."""

from importlib import import_module

import pytest
from django.apps import apps

from base.vault.crypto import rename, seal
from base.vault.models import Secret

pytestmark = pytest.mark.django_db
OLD, NEW = "mail_server.7.password", "shiso:base.mail_server.7.password"


def move(old: str, new: str) -> None:
    rename(Secret.objects, {old: new})


@pytest.mark.parametrize("stored", ["opened-by-no-key", None])
def test_the_new_names_of_what_cannot_be_read_are_printed(capsys, stored):
    """`None`: a key opens the text, and it was sealed for neither name."""
    text = stored or seal("another.name", "the-value")
    row = Secret.objects.create(name=OLD, ciphertext=text)
    move(OLD, NEW)
    printed = capsys.readouterr().out
    assert f"Secret {row.pk} ({NEW})" in printed
    assert text not in printed and "the-value" not in printed


def test_a_text_that_fits_the_name_it_returns_to_is_not_reported(capsys):
    """Renamed while no key opened it, so still sealed for the old name; the key is back."""
    Secret.objects.create(name=NEW, ciphertext=seal(OLD, "the-value"))
    move(NEW, OLD)
    assert capsys.readouterr().out == ""


def test_the_first_upgrade_names_it_too(capsys):
    row = Secret.objects.create(name="smtp.password", ciphertext="opened-by-no-key")
    import_module("base.vault.migrations.0002_name_inside_ciphertext").tie(apps, None)
    assert f"Secret {row.pk} (smtp.password)" in capsys.readouterr().out
