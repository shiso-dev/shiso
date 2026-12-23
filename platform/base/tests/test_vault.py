"""The secrets vault (M06-4, decision 0170 point 6): write-only, own key, audited."""

import json

import pytest
from cryptography.fernet import Fernet, InvalidToken
from django.core.management import call_command
from django.db import connection

from base.accounts.models import IdempotencyRecord
from base.audit.models import AuditEvent
from base.tests.authority_helpers import api_as, grant, make_user
from base.tests.authority_helpers import users as users  # noqa: F401
from base.tests.authority_helpers import world as world  # noqa: F401
from base.vault import services as vault
from base.vault.crypto import cipher
from base.vault.models import Secret

pytestmark = pytest.mark.django_db

LIST = "/api/v1/models/vault.secret/"
SENTINEL = "s3ntinel-never-shown-9f2c"


def stored_column(name: str) -> str:
    with connection.cursor() as cursor:
        cursor.execute("SELECT ciphertext FROM vault_secret WHERE name = %s", [name])
        return str(cursor.fetchone()[0])


def everything_returned(admin, secret_id: int) -> str:
    """Every read an administrator has: list, detail, search, ordering, the CSV-like condition."""
    pages = [
        admin.get(LIST),
        admin.get(f"{LIST}{secret_id}"),
        admin.get(LIST, {"search": SENTINEL}),
        admin.get(LIST, {"ordering": "ciphertext"}),
        admin.get(LIST, {"domain": json.dumps([["name", "=", "smtp.password"]])}),
    ]
    return "".join(page.content.decode() for page in pages)


# (a) encrypted at rest, write-only everywhere ------------------------------------------------


def test_a_secret_set_through_the_api_is_stored_encrypted_and_never_read_back(users):  # noqa: F811
    admin = api_as(users["admin"])
    made = admin.post(LIST, {"name": "smtp.password", "value": SENTINEL}, format="json")
    assert made.status_code == 201, made.content
    assert SENTINEL not in made.content.decode()
    column = stored_column("smtp.password")
    assert column and SENTINEL not in column
    assert vault.get("smtp.password") == SENTINEL  # the one function code reads through
    seen = everything_returned(admin, made.json()["id"])
    assert SENTINEL not in seen and column not in seen
    assert not {"value", "ciphertext"} & set(admin.get(f"{LIST}{made.json()['id']}").json())


def test_a_secret_is_replaced_never_read_and_the_replacement_is_not_echoed(users):  # noqa: F811
    admin = api_as(users["admin"])
    secret_id = admin.post(LIST, {"name": "hook.key", "value": "first"}, format="json").json()["id"]
    done = admin.patch(f"{LIST}{secret_id}", {"value": SENTINEL}, format="json")
    assert done.status_code == 200 and SENTINEL not in done.content.decode()
    assert vault.get("hook.key") == SENTINEL
    assert admin.patch(f"{LIST}{secret_id}", {"name": "renamed"}, format="json").status_code == 400
    assert admin.post(LIST, {"name": "no.value"}, format="json").status_code == 400


def test_set_replace_and_delete_are_audited_without_the_value(users):  # noqa: F811
    admin = api_as(users["admin"])
    secret_id = admin.post(LIST, {"name": "hook.key", "value": SENTINEL}, format="json").json()[
        "id"
    ]
    admin.patch(f"{LIST}{secret_id}", {"value": SENTINEL + "2"}, format="json")
    assert admin.delete(f"{LIST}{secret_id}").status_code == 204
    events = list(AuditEvent.objects.filter(action__startswith="secret.").order_by("id"))
    assert [e.action for e in events] == ["secret.set", "secret.replaced", "secret.deleted"]
    assert all(e.detail.get("name") == "hook.key" for e in events)
    assert SENTINEL not in json.dumps([e.detail for e in events])
    with pytest.raises(Secret.DoesNotExist):
        vault.get("hook.key")


def test_only_administrators_touch_secrets(users):  # noqa: F811
    developer = make_user("dev")
    grant(developer, "developer")
    for who in (developer, users["nobody"]):
        client = api_as(who)
        assert client.get(LIST).status_code == 403
        assert client.post(LIST, {"name": "x", "value": "y"}, format="json").status_code == 403
    assert not Secret.objects.exclude(name__startswith=vault.RESERVED).exists()


# (b) rotation ------------------------------------------------------------------------------


def test_rotating_the_key_keeps_every_secret_readable_and_the_old_key_stops_working(settings):
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    Secret.objects.all().delete()  # SHISO's own keys were stored under the key of the settings
    settings.SHISO_KEYS = {**settings.SHISO_KEYS, "vault": [old]}
    for name in ("one", "two", "three"):
        vault.store(None, name, f"value-{name}")
    settings.SHISO_KEYS = {**settings.SHISO_KEYS, "vault": [new, old]}
    call_command("rotate_secret_keys", verbosity=0)
    settings.SHISO_KEYS = {**settings.SHISO_KEYS, "vault": [new]}
    assert [vault.get(n) for n in ("one", "two", "three")] == [
        "value-one",
        "value-two",
        "value-three",
    ]
    settings.SHISO_KEYS = {**settings.SHISO_KEYS, "vault": [old]}
    for name in ("one", "two", "three"):
        with pytest.raises(InvalidToken):
            vault.get(name)


def test_rotation_also_re_encrypts_the_stored_responses(users, settings):  # noqa: F811
    old, new = settings.SHISO_KEYS["idempotency"][0], Fernet.generate_key().decode()
    api_as(users["admin"]).post(
        "/api/v1/models/tenancy.client/", {"name": "Acme", "slug": "acme"},
        format="json", headers={"Idempotency-Key": "k-1"},
    )  # fmt: skip
    settings.SHISO_KEYS = {**settings.SHISO_KEYS, "idempotency": [new, old]}
    call_command("rotate_secret_keys", verbosity=0)
    payload = IdempotencyRecord.objects.get(key="k-1").payload.encode()
    Fernet(new).decrypt(payload)
    with pytest.raises(InvalidToken):
        Fernet(old).decrypt(payload)


# (c) the idempotency store has a key of its own -----------------------------------------------


def test_the_idempotency_store_no_longer_uses_the_mfa_key(users, settings):  # noqa: F811
    api_as(users["admin"]).post(
        "/api/v1/models/tenancy.client/", {"name": "Acme", "slug": "acme"},
        format="json", headers={"Idempotency-Key": "k-1"},
    )  # fmt: skip
    payload = IdempotencyRecord.objects.get(key="k-1").payload.encode()
    with pytest.raises(InvalidToken):
        Fernet(settings.SHISO_KEYS["mfa"][0].encode()).decrypt(payload)
    assert cipher("idempotency").decrypt(payload)
    assert set(settings.SHISO_KEYS["idempotency"]).isdisjoint({settings.SHISO_KEYS["mfa"][0]})
    assert set(settings.SHISO_KEYS["vault"]).isdisjoint(set(settings.SHISO_KEYS["idempotency"]))


def test_a_secret_in_a_request_is_not_in_the_stored_request_digest(users):  # noqa: F811
    import hashlib

    api_as(users["admin"]).post(
        LIST, {"name": "smtp.password", "value": "guessable"}, format="json",
        headers={"Idempotency-Key": "k-2"},
    )  # fmt: skip
    digest = IdempotencyRecord.objects.get(key="k-2").request_hash
    body = {"m": "POST", "p": LIST, "d": {"name": "smtp.password", "value": "guessable"}}
    assert digest != hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
