"""The secrets of mail servers and channels are SHISO's own: the Secrets screen does not reach
them, and an installed SHISO moves its stored ones to the reserved names."""

from importlib import import_module
from typing import Any

import pytest
from django.apps import apps
from rest_framework.test import APIClient

from base.mail_server.models import MailServer
from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from base.vault import services as vault
from base.vault.crypto import seal
from base.vault.models import Secret
from monitoring.models import Channel
from monitoring.tests.channel_helpers import make_channel

pytestmark = pytest.mark.django_db
SECRETS = "/api/v1/models/vault.secret/"
LONGEST_HEADER = "header_value_" + "x" * 64
MIGRATIONS = (
    "base.mail_server.migrations.0003_password_reserved_name",
    "monitoring.migrations.0013_secrets_reserved_names",
)


def server() -> MailServer:
    return MailServer.objects.create(
        name="Main", host="smtp.example.com", from_address="shiso@example.com"
    )


def channel() -> Any:
    return make_channel("webhook", url="https://hooks.example.com/x")


@pytest.fixture
def api() -> APIClient:
    ensure_roles()
    client = APIClient()
    client.force_authenticate(make_admin("names-admin"))
    return client


def test_the_secrets_screen_does_not_reach_them(api):
    mail, hook = server(), channel()
    mail.set_password("the-password")
    hook.set_secret("signing_secret", "the-key")
    hook.set_secret(LONGEST_HEADER, "the-value")
    assert api.get(SECRETS).json()["results"] == []
    typed = {"name": f"mail_server.{mail.pk}.password", "value": "somebody-elses"}
    assert api.post(SECRETS, typed, format="json").status_code == 201
    assert mail.read_password() == "the-password"
    assert hook.secret(LONGEST_HEADER) == "the-value"
    assert list(hook.extra_headers()) == ["x" * 64]
    mail.delete()
    hook.delete()
    assert [s.name for s in Secret.objects.filter(name__startswith=vault.RESERVED + "base.m")] == []
    assert not Secret.objects.filter(name__contains="monitoring.channel.").exists()


def stored() -> dict[str, str]:
    """Without the key a migration of another module made at installation."""
    rows = Secret.objects.exclude(name__startswith=f"{vault.RESERVED}server_config.")
    return dict(rows.values_list("name", "ciphertext"))


def move(direction: str) -> None:
    for name in MIGRATIONS:
        (operation,) = import_module(name).Migration.operations
        getattr(operation, direction)(apps, None)


def installed_before() -> tuple[MailServer, dict[str, str]]:
    """Rows as the earlier version left them, and what each one holds."""
    mail, hook = server(), channel()
    held = {
        f"mail_server.{mail.pk}.password": "the-password",
        f"monitoring.channel.{hook.pk}.signing_secret": "the-key",
        f"monitoring.channel.{hook.pk}.signing_secret_next": "the-next-key",
        f"monitoring.channel.{hook.pk}.{LONGEST_HEADER}": "the-value",
        f"monitoring.channel.{hook.pk}.api_token": "an add-on kind's own",
    }
    # a person's own names, also ones that look alike
    held |= {"load.test": "own", "mail_server.999.password": "no such server"}
    held[f"monitoring.channel.{hook.pk}0.signing_secret"] = "no such channel"
    for name, value in held.items():
        Secret.objects.create(name=name, ciphertext=seal(name, value))
    return mail, held


def channel_of(held: dict[str, str]) -> str:
    return next(n for n in held if n.endswith(".api_token")).split(".")[2]


def test_stored_secrets_move_to_the_reserved_names_and_back(api):
    mail, held = installed_before()
    before = stored()
    gone = f"monitoring.channel.{channel_of(held)}0."
    own = {n for n in held if n.startswith(("load.", gone, "mail_server.999."))}
    move("code")
    moved = {
        (n if n in own else f"{vault.RESERVED}{'base.' if n.startswith('mail') else ''}{n}"): v
        for n, v in held.items()
    }
    assert {name: vault.get(name) for name in stored()} == moved
    assert {n: stored()[n] for n in own} == {n: before[n] for n in own}
    assert mail.read_password() == "the-password"
    hook = Channel.objects.get(pk=channel_of(held))
    assert hook.secret("api_token") == "an add-on kind's own"
    move("reverse_code")
    assert {name: vault.get(name) for name in stored()} == held


def test_a_secret_no_key_opens_keeps_its_text_and_takes_the_new_name(api, capsys):
    mail = server()
    old = f"mail_server.{mail.pk}.password"
    Secret.objects.create(name=old, ciphertext="opened-by-no-key")
    move("code")
    assert stored() == {mail.secret_name: "opened-by-no-key"}
    assert "no key of SHISO_VAULT_KEYS opens it" in capsys.readouterr().out
    move("reverse_code")
    assert stored() == {old: "opened-by-no-key"}


def test_going_back_leaves_a_name_that_somebody_took_meanwhile(api, capsys):
    mail = server()
    mail.set_password("the-password")
    old = f"mail_server.{mail.pk}.password"
    vault.store(None, old, "typed-since")
    move("reverse_code")
    assert (vault.get(old), mail.read_password()) == ("typed-since", "the-password")
    printed = capsys.readouterr().out
    assert "is taken" in printed and "again" in printed
