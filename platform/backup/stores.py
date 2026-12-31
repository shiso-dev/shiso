"""Where the backups of an environment lie on a destination, and the password of each such store.

The process that sends or fetches a backup has no recovery key. It makes a row without a password;
the job `make_store_passwords`, which has the key, puts the password into the vault. What a path and
a password are is decided in `base/backup_storage/keys.py`, and never changes."""

from contextlib import suppress
from datetime import datetime, timedelta

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from backup.models import BackupCopy, Repository
from base.backup_storage import keys
from base.backup_storage.models import Destination
from base.backup_storage.services import destinations_for
from base.tenancy.models import Environment
from base.vault import services as vault
from base.vault.models import Secret
from fleet.operations import services

AHEAD = timedelta(days=7)  # so long before a month begins its stores are made
HOLDS_BACKUPS = "Backups are kept here, so its client and its place cannot change."
NOT_FOR_IT = "This environment may not keep new backups on this destination."


class NoStore(Exception):
    """This environment has no such store, or its password is not made yet."""


def period(destination: Destination, now: datetime) -> str:
    """On locked storage nothing in a store can be cleaned up, so each month begins a new one."""
    locked = destination.protection == Destination.Protection.UNCHANGEABLE
    return f"{now:%Y-%m}" if locked else keys.ALWAYS


@transaction.atomic
def store_for(
    environment: Environment, destination: Destination, *, now: datetime | None = None
) -> Repository | None:
    """The store that a new backup goes to; the first time it is made, without its password. None
    while there is no recovery key for it."""
    # The lock: a destination that gets a store does not move at the same moment.
    allowed = destinations_for(environment).select_for_update(of=("self",))
    where = allowed.filter(pk=destination.pk).first()
    if where is None:
        raise PermissionDenied(NOT_FOR_IT)
    if (key := keys.key_for_new_store()) is None:
        return None
    month = period(where, now or timezone.now())
    same = Repository.objects.filter(
        environment=environment, destination=where, key=key.fingerprint, period=month
    )
    store = same.order_by("-number").first()
    if store is None or store.closed_at is not None:
        number = store.number + 1 if store else 1
        path = keys.store_path(where, environment.pk, key.fingerprint, month, number)
        store = same.create(
            environment=environment, destination=where, key=key.fingerprint, period=month,
            number=number, path=path,
        )  # fmt: skip
    if store.expires_at is not None:  # it was over, and is used again
        store.expires_at = None
        store.save(update_fields=["expires_at"])
    return store


@transaction.atomic
def password_of(environment: Environment, pk: int) -> str:
    """For the secrets of a job of this environment, and of no other. From now on something can be
    in the store."""
    ready = Repository.objects.select_for_update().filter(
        environment=environment, ready_at__isnull=False, expires_at=None, closed_at=None
    )
    if (store := ready.filter(pk=pk).first()) is None:
        raise NoStore("This environment has no such store, or its password is not made yet.")
    if store.given_at is None:
        store.given_at = timezone.now()
        store.save(update_fields=["given_at"])
    return vault.get(store.secret_name)


def forget_password(instance: Repository, **kwargs: object) -> None:
    """After a store's row is deleted, one alone or by the prune."""
    Secret.objects.filter(name=instance.secret_name).delete()


def needed_keys() -> set[str]:
    """The recovery keys of the stores that can hold a backup (`keys.register_need`)."""
    # a closed one was looked into and holds files
    held = Q(given_at__isnull=False) | Q(closed_at__isnull=False)
    kept = Repository.objects.filter(held, expires_at=None)
    return set(kept.values_list("key", flat=True))


def make_passwords(*, now: datetime | None = None) -> int:
    """How many were made. For the process that has the recovery key."""
    now = now or timezone.now()
    keys.write_fingerprints()
    _expire_unused(now)
    _make_next_month(now)
    waiting = Repository.objects.filter(ready_at=None, expires_at=None)
    return sum(_make_password(pk) for pk in waiting.values_list("pk", flat=True))


@transaction.atomic
def _make_password(pk: int) -> bool:
    waiting = Repository.objects.select_for_update().filter(ready_at=None, expires_at=None)
    if (store := waiting.filter(pk=pk).first()) is None:
        return False
    word = keys.password(keys.recovery_key(store.key), keys.STORE, store.path)
    vault.store(None, store.secret_name, word, "The password of a backup store")
    store.ready_at = timezone.now()
    store.save(update_fields=["ready_at"])
    return True


def _sent_to_again() -> list[int]:
    """The stores that copies on their way go to while they still name the store that SHISO saw
    them in (`send._link`): only the plan of the send names the new one."""
    state = BackupCopy.State
    coming = BackupCopy.objects.filter(
        state__in=(state.WAITING, state.SENDING, state.UNHEARD),
        operation__isnull=False,
        seen_at__isnull=False,
    ).select_related("operation")
    return [services.latest_effects(one.operation)[0]["store"] for one in coming if one.operation]


@transaction.atomic
def _expire_unused(now: datetime) -> None:
    """Stores that no server was ever given, no new backup goes to and no copy is on its way to.
    One that a server had can hold backups: only whoever removes the last of them may say that it
    is over."""
    key = keys.key_for_new_store()
    past = ~Q(period=keys.ALWAYS) & Q(period__lt=f"{now:%Y-%m}")
    replaced = ~Q(key=key.fingerprint) if key else Q()
    held = BackupCopy.objects.exclude(state=BackupCopy.State.FAILED).exclude(repository=None)
    unused = (
        Repository.objects.filter(past | replaced, given_at=None, expires_at=None)
        .exclude(pk__in=held.values("repository"))
        .exclude(pk__in=_sent_to_again())
    )
    # a failed copy lets go, so that the prune can remove its store
    BackupCopy.objects.filter(repository__in=unused).update(repository=None)
    unused.update(expires_at=timezone.now())


def _make_next_month(now: datetime) -> None:
    """So the first backup of a month does not wait for a password."""
    soon, this = now + AHEAD, f"{now:%Y-%m}"
    if f"{soon:%Y-%m}" == this:
        return
    rows = Repository.objects.filter(period=this, expires_at=None, environment__isnull=False)
    for store in rows.select_related("environment", "destination").order_by("pk"):
        assert store.environment is not None  # the filter above
        with suppress(PermissionDenied):  # archived, or no longer proven: no new backup goes there
            store_for(store.environment, store.destination, now=soon)
