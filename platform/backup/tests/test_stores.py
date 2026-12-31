"""The place of each backup store and its password: which key it belongs to, whom it opens, where
the password never shows, and when a store is gone."""

import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from io import StringIO
from typing import Any

import pytest
from cryptography.fernet import Fernet
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.db.models import ProtectedError
from django.utils import timezone

from backup import stores
from backup.models import Repository
from base.accounts.authority import AuthorityContext
from base.accounts.retention import prune_expired_rows
from base.backup_storage import keys
from base.backup_storage.models import Destination, RecoveryKey
from base.tests.authority_helpers import grant, make_user
from base.tests.authority_helpers import world as world
from base.tests.backup_storage_helpers import names as names
from base.tests.backup_storage_helpers import of, storage  # noqa: F401
from base.tests.test_backup_storage_security import _roles, boss, everything_stored, made
from base.vault import services as vault
from base.vault.crypto import fingerprint
from base.vault.models import Secret
from base.view_engine import access

pytestmark = pytest.mark.django_db
__all__ = ["_roles", "boss"]  # fixtures
OLD, NEW = Fernet.generate_key().decode(), Fernet.generate_key().decode()
DECEMBER = datetime(2026, 12, 10, 12, tzinfo=UTC)


@pytest.fixture(autouse=True)
def one_key(settings: Any) -> None:
    settings.SHISO_RECOVERY_KEYS = [OLD]
    keys.write_fingerprints()


def place(client: Any, name: str = "Store", locked: bool = False) -> Destination:
    word = Destination.Protection.UNCHANGEABLE if locked else Destination.Protection.CHANGEABLE
    return Destination.objects.create(
        name=name, kind="s3", client=client, endpoint="https://s3.example.com", bucket="backups",
        folder="odoo", protection=word, protection_seen_at=timezone.now(),
    )  # fmt: skip


def fill(now: datetime | None = None) -> None:
    stores.make_passwords(now=now or timezone.now())


def store_of(env: Any, where: Destination, now: datetime | None = None) -> Repository:
    found = stores.store_for(env, where, now=now or timezone.now())
    assert found is not None
    return found


# the password opens one store ------------------------------------------------------------------


def test_the_password_in_the_vault_is_what_openssl_makes_of_the_kept_path(world: Any) -> None:
    store = store_of(world.envs["A1-prod"], place(world.a))
    fill()
    program = shutil.which("openssl")
    assert program
    done = subprocess.run(  # noqa: S603
        [
            program, "kdf", "-keylen", "32", "-kdfopt", "digest:SHA256", "-kdfopt", f"key:{OLD}",
            "-kdfopt", f"info:shiso-store-v1:{store.path}", "HKDF",
        ],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    wanted = done.stdout.strip().replace(":", "").lower()
    assert vault.get(f"shiso:backup.repository.{store.pk}") == wanted
    assert stores.password_of(world.envs["A1-prod"], store.pk) == wanted


def test_the_path_is_kept_and_never_worked_out_again(world: Any) -> None:
    """The installation's id is made anew when its row is missing."""
    from base.tenancy.models import PartnerInstallation

    env, where = world.envs["A1-prod"], place(world.a)
    store = store_of(env, where)
    before = store.path
    assert before.endswith(f"/{where.code}/e{env.pk}/{fingerprint('recovery', OLD)}/all")
    PartnerInstallation.objects.all().delete()
    PartnerInstallation.objects.create()
    fill()
    store.refresh_from_db()
    assert store.path == before
    assert stores.password_of(env, store.pk) == keys.password(OLD, keys.STORE, before)


def test_no_two_stores_have_one_password(world: Any) -> None:
    a, stage = world.envs["A1-prod"], world.envs["A1-stg"]
    locked, plain = place(world.a, "1", locked=True), place(world.a, "2")
    found = [
        (a, store_of(a, locked, DECEMBER)),
        (a, store_of(a, locked, DECEMBER + timedelta(days=31))),
        (a, store_of(a, plain)),
        (stage, store_of(stage, plain)),
        (stage, store_of(stage, locked, DECEMBER)),
    ]
    fill(DECEMBER)
    assert len({stores.password_of(env, store.pk) for env, store in found}) == 5
    assert store_of(a, plain).pk == found[2][1].pk  # asked again: the same one


def test_a_store_never_opens_for_another_environment(world: Any) -> None:
    ours, theirs = world.envs["A1-prod"], world.envs["B1-prod"]
    store = store_of(ours, place(world.a))
    fill()
    for other in (theirs, world.envs["A1-stg"]):
        with pytest.raises(stores.NoStore):
            stores.password_of(other, store.pk)


def test_a_store_is_made_only_where_the_environment_may_go(world: Any) -> None:
    ours, theirs = place(world.a, "a"), place(world.b, "b")
    shared, gone = place(None, "shared"), place(world.a, "gone")
    Destination.objects.filter(pk=gone.pk).update(active=False)
    for where in (theirs, shared, gone):
        with pytest.raises(PermissionDenied):
            stores.store_for(world.envs["A1-prod"], where)
    assert not Repository.objects.exists()
    assert store_of(world.envs["A1-prod"], ours)


# who sees it -----------------------------------------------------------------------------------


def test_a_person_sees_the_stores_of_their_environments_only(world: Any) -> None:
    ours = store_of(world.envs["A1-prod"], place(world.a, "a"))
    store_of(world.envs["B1-prod"], place(world.b, "b"))
    ann = make_user("ann")
    grant(ann, "developer", client=world.a)
    seen = access.load().scoped("backup.Repository", AuthorityContext.for_user(ann))
    assert [row.pk for row in seen] == [ours.pk]


def test_neither_password_nor_recovery_key_shows(world: Any, boss: Any, caplog: Any) -> None:
    store = store_of(world.envs["A1-prod"], place(world.a))
    out = StringIO()
    call_command("make_store_passwords", stdout=out)
    word = stores.password_of(world.envs["A1-prod"], store.pk)
    secret = Secret.objects.get(name=f"shiso:backup.repository.{store.pk}")
    url = "/api/v1/models/vault.secret/"
    answers = [
        boss.get(url), boss.get(f"{url}{secret.pk}"), boss.delete(f"{url}{secret.pk}"),
        boss.patch(f"{url}{secret.pk}", {"value": "x"}, format="json"),
        boss.post(url, {"name": secret.name, "value": "x"}, format="json"),
    ]  # fmt: skip
    assert [a.status_code for a in answers] == [200, 404, 404, 404, 400]
    assert secret.name not in answers[0].content.decode()
    said = "".join(a.content.decode() for a in answers) + out.getvalue() + caplog.text
    for planted in (word, OLD):
        assert planted not in said + everything_stored()
    assert vault.get(secret.name) == word


# when it is made -------------------------------------------------------------------------------


def test_a_store_waits_for_its_password_and_for_the_first_key(world: Any) -> None:
    env, where = world.envs["A1-prod"], place(world.a)
    RecoveryKey.objects.all().delete()  # the job has never run
    assert stores.store_for(env, where) is None
    fill()
    store = store_of(env, where)
    with pytest.raises(stores.NoStore):
        stores.password_of(env, store.pk)
    fill()
    assert stores.password_of(env, store.pk)


def test_a_new_key_waits_for_its_kit_and_the_old_one_stays_while_it_is_needed(
    world: Any, settings: Any, boss: Any
) -> None:
    env, where = world.envs["A1-prod"], place(world.a)
    keys.confirm(RecoveryKey.objects.get(), make_user("kit"))
    first = store_of(env, where)
    fill()
    stores.password_of(env, first.pk)  # a server has it, so a backup can be in it
    settings.SHISO_RECOVERY_KEYS = [NEW, OLD]
    fill()
    assert store_of(env, where).pk == first.pk
    keys.confirm(RecoveryKey.objects.get(position=0), make_user("kit2"))
    second = store_of(env, where)
    assert second.key == fingerprint("recovery", NEW) and second.pk != first.pk
    assert fingerprint("recovery", OLD) in keys.still_needed()
    settings.SHISO_RECOVERY_KEYS = [NEW]
    with pytest.raises(keys.NoRecoveryKey):
        fill()
    Repository.objects.filter(pk=first.pk).update(expires_at=timezone.now())
    fill()  # the last backup made with it is gone


def test_the_store_of_the_next_month_is_ready_before_it_begins(world: Any) -> None:
    env, locked = world.envs["A1-prod"], place(world.a, "1", locked=True)
    store_of(env, locked, DECEMBER)
    store_of(env, place(world.a, "2"), DECEMBER)
    fill(datetime(2026, 12, 24, 23, tzinfo=UTC))
    assert not Repository.objects.filter(period="2027-01").exists()
    fill(datetime(2026, 12, 25, 1, tzinfo=UTC))
    january = Repository.objects.get(period="2027-01")
    assert january.destination == locked and january.ready_at
    assert store_of(env, locked, datetime(2027, 1, 1, tzinfo=UTC)).pk == january.pk


def test_no_store_is_made_ahead_where_the_environment_may_no_longer_go(world: Any) -> None:
    locked = place(world.a, locked=True)
    store_of(world.envs["A1-prod"], locked, DECEMBER)
    Destination.objects.filter(pk=locked.pk).update(active=False)
    fill(datetime(2026, 12, 28, tzinfo=UTC))
    assert Repository.objects.count() == 1


# when it goes ----------------------------------------------------------------------------------


def test_only_a_store_that_never_held_a_backup_expires_by_itself(world: Any) -> None:
    locked = place(world.a, locked=True)
    used = store_of(world.envs["A1-prod"], locked, DECEMBER)
    never = store_of(world.envs["A1-stg"], locked, DECEMBER)
    fill(DECEMBER)
    stores.password_of(world.envs["A1-prod"], used.pk)
    fill(DECEMBER + timedelta(days=200))
    used.refresh_from_db()
    never.refresh_from_db()
    assert used.expires_at is None and never.expires_at is not None
    with pytest.raises(stores.NoStore):
        stores.password_of(world.envs["A1-stg"], never.pk)


def test_an_expired_store_takes_its_password_with_it(world: Any) -> None:
    store = store_of(world.envs["A1-prod"], place(world.a))
    fill()
    Repository.objects.update(expires_at=timezone.now() - timedelta(days=40))
    prune_expired_rows(30)
    assert not Repository.objects.exists()
    assert not Secret.objects.filter(name=f"shiso:backup.repository.{store.pk}").exists()


def test_a_destination_with_a_store_stays_where_it_is(
    world: Any,
    boss: Any,
    names: Any,  # noqa: F811
    storage: Any,  # noqa: F811
) -> None:
    pk = made(boss, client=world.a.pk)
    where = Destination.objects.get(pk=pk)
    moves: list[dict[str, Any]] = [
        {"client": None}, {"client": world.b.pk}, {"bucket": "other"}, {"folder": "other"},
        {"endpoint": "https://other.example.com", "secret_key": "x"},
    ]  # fmt: skip
    store_of(world.envs["A1-prod"], where)
    for move in moves:
        answer = boss.patch(of(pk), move, format="json")
        assert answer.status_code == 400, (move, answer.content)
        assert stores.HOLDS_BACKUPS in answer.content.decode()
    assert boss.patch(of(pk), {"name": "Renamed"}, format="json").status_code == 200
    with pytest.raises(ProtectedError):
        where.delete()
    Repository.objects.all().delete()
    assert boss.patch(of(pk), {"bucket": "other"}, format="json").status_code == 200
