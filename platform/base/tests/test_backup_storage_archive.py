"""Archiving a destination, bringing it back and deleting it: what it does, and who may."""

from typing import Any

import pytest
from django.db.models import ProtectedError
from django.utils import timezone
from rest_framework.test import APIClient

from base.audit.models import AuditEvent
from base.backup_storage.models import Destination
from base.backup_storage.services import ARCHIVED, destinations_for, usable_by
from base.tests.authority_helpers import world  # noqa: F401
from base.tests.backup_storage_helpers import (  # noqa: F401
    LIST,
    PRIVATE_IP,
    names,
    of,
    storage,
)
from base.tests.test_backup_storage_security import _roles, boss, made, person
from base.vault.models import Secret

pytestmark = pytest.mark.django_db
__all__ = ["_roles", "boss"]  # fixtures


def listed(api: Any, query: str = "") -> set[int]:
    answer = api.get(f"{LIST}?{query}")
    assert answer.status_code == 200, answer.content
    return {row["id"] for row in answer.json()["results"]}


def act(api: Any, pk: int, action: str) -> Any:
    return api.post(of(pk, action), {}, format="json")


def audited(pk: int, action: str) -> int:
    return AuditEvent.objects.filter(action=f"destination.{action}", target_id=str(pk)).count()


def test_an_archived_one_takes_no_new_backups_and_can_come_back(world: Any, boss: Any) -> None:  # noqa: F811
    pk, other = made(boss, client=world.a.pk), made(boss, name="Other", client=world.a.pk)
    env = world.envs["A1-prod"]
    assert act(boss, pk, "archive").status_code == 200
    row = boss.get(of(pk)).json()  # its old backups still name it
    assert row["active"] is False and row["unused_because"] == ARCHIVED
    assert row["has_secret"] is True  # and need its login
    assert {one.pk for one in destinations_for(env)} == {other}
    assert listed(boss) == {other}
    assert listed(boss, "active=false") == {pk} and listed(boss, "active=true") == {other}
    assert boss.get(f"{LIST}?active=maybe").status_code == 400

    assert act(boss, pk, "unarchive").status_code == 200
    assert {one.pk for one in destinations_for(env)} == {pk, other} == listed(boss)
    assert (audited(pk, "archived"), audited(pk, "unarchived")) == (1, 1)


def test_what_is_so_already_is_refused_and_not_audited(boss: Any) -> None:
    pk = made(boss)
    assert act(boss, pk, "unarchive").status_code == 409
    assert act(boss, pk, "archive").status_code == 200
    assert act(boss, pk, "archive").status_code == 409
    assert (audited(pk, "archived"), audited(pk, "unarchived")) == (1, 0)
    offered = boss.get(of(pk)).json()["actions"]
    assert offered["unarchive"]["allowed"] is True and offered["archive"]["allowed"] is False


def test_a_shared_one_comes_back_only_with_its_proof(boss: Any) -> None:
    """Archiving proves nothing and forgets nothing."""
    pk = made(boss)
    for proven, serves in ((False, set()), (True, {pk})):
        if proven:
            Destination.objects.filter(pk=pk).update(
                protection="unchangeable", protection_seen_at=timezone.now()
            )
        assert act(boss, pk, "archive").status_code == 200
        assert not usable_by(None).exists()
        assert act(boss, pk, "unarchive").status_code == 200
        assert {one.pk for one in usable_by(None)} == serves


@pytest.mark.parametrize("archived", [False, True])
def test_only_an_administrator_archives_and_deletes(world: Any, boss: Any, archived: bool) -> None:  # noqa: F811
    own, shared = made(boss, client=world.a.pk), made(boss, name="Shared")
    Destination.objects.update(active=not archived)
    for role in ("developer", "operations"):
        who = person(role, role, client=world.a)
        for pk in (own, shared):
            assert who.get(of(pk)).status_code == 200  # it is there for this person
            calls = [act(who, pk, "archive"), act(who, pk, "unarchive"), who.delete(of(pk))]
            assert [answer.status_code for answer in calls] == [403] * 3
            offered = who.get(of(pk)).json()["actions"]
            assert not any(one["allowed"] for one in offered.values())
    nobody = APIClient()
    calls = [act(nobody, own, "archive"), nobody.delete(of(own)), nobody.get(of(own))]
    assert {answer.status_code for answer in calls} <= {401, 403}
    assert Destination.objects.filter(active=not archived).count() == 2
    assert Secret.objects.filter(name__contains="base.destination").count() == 2


@pytest.mark.parametrize("archived", [False, True])
def test_another_clients_is_not_found_archived_or_not(
    world: Any,  # noqa: F811
    boss: Any,
    archived: bool,
) -> None:
    theirs = made(boss, name="Store of Zeta", client=world.b.pk)
    Destination.objects.update(active=not archived)
    ann = person("ann", client=world.a)
    calls = [
        ann.get(of(theirs)),
        act(ann, theirs, "archive"),
        act(ann, theirs, "unarchive"),
        ann.delete(of(theirs)),
    ]
    none = [
        ann.get(of(theirs + 1000)),
        act(ann, theirs + 1000, "archive"),
        act(ann, theirs + 1000, "unarchive"),
        ann.delete(of(theirs + 1000)),
    ]
    assert [answer.status_code for answer in calls] == [404] * 4
    # the same words as for one that never was: no answer says that it exists
    assert [answer.content for answer in calls] == [answer.content for answer in none]
    for query in ("active=false", "active=true", "search=Zeta", f"client={world.b.pk}"):
        assert listed(ann, query) == set()
    assert Destination.objects.get().active is not archived
    assert Secret.objects.filter(name=f"shiso:base.destination.{theirs}").exists()


def test_deleting_takes_the_login_along_and_is_audited(boss: Any) -> None:
    pk, stays = made(boss), made(boss, name="Stays")
    assert boss.delete(of(pk)).status_code == 204
    assert boss.get(of(pk)).status_code == 404 and boss.delete(of(pk)).status_code == 404
    left = Secret.objects.filter(name__contains="base.destination").values_list("name", flat=True)
    assert list(left) == [f"shiso:base.destination.{stays}"]
    assert audited(pk, "deleted") == 1


def test_one_that_is_still_named_keeps_its_row_and_its_login(boss: Any, monkeypatch: Any) -> None:
    """What the store of a module does later with `on_delete=PROTECT`."""
    from django.db import models

    def named(self: Any, *args: Any, **kwargs: Any) -> Any:
        raise ProtectedError("a store names it", set())

    pk = made(boss)
    monkeypatch.setattr(models.Model, "delete", named)
    assert boss.delete(of(pk)).status_code == 409
    assert Destination.objects.filter(pk=pk).exists()
    assert Secret.objects.filter(name=f"shiso:base.destination.{pk}").exists()
    assert audited(pk, "deleted") == 0


def test_a_test_that_ends_after_the_deletion_writes_nothing(
    boss: Any,
    storage: Any,  # noqa: F811
    monkeypatch: Any,
) -> None:
    from base.backup_storage import services

    pk, asked = made(boss), services._ask

    def deleted_meanwhile(destination: Any) -> Any:
        found = asked(destination)
        assert boss.delete(of(pk)).status_code == 204
        return found

    monkeypatch.setattr(services, "_ask", deleted_meanwhile)
    assert services.test(pk) is None
    assert not Destination.objects.exists() and audited(pk, "tested") == 0


def test_an_archived_one_can_still_be_corrected_but_not_moved_inside(
    boss: Any,
    names: Any,  # noqa: F811
) -> None:
    """Archiving is no way round the check of the address."""
    pk = made(boss)
    assert act(boss, pk, "archive").status_code == 200
    names["inside.example.com"] = PRIVATE_IP
    inside = {"endpoint": "https://inside.example.com", "secret_key": "another"}
    assert boss.patch(of(pk), inside, format="json").status_code == 400
    assert boss.patch(of(pk), {"active": True}, format="json").status_code == 400  # by its action
    assert boss.patch(of(pk), {"name": "Corrected"}, format="json").status_code == 200
    assert Destination.objects.get().active is False
