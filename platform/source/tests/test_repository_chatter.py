"""The chatter of a repository: what its history shows, to whom, and that it ends with it."""

from typing import Any

import pytest
from django.db import connection

from base.accounts.models import Grant, Role, RoleCapability, User
from base.modules.apply import migrate_to_zero
from base.tests.authority_helpers import world  # noqa: F401
from base.tests.m02_world import ensure_roles
from mail.models import Follower, Message, Notification
from mail.permission_keys import MAIL_CLEAR_HISTORY
from source import services
from source.models import Repository
from source.tests.repository_helpers import (  # noqa: F401
    LIST,
    PRIVATE_IP,
    SSH,
    add,
    api_of,
    confirmed,
    host,
    names,
    of,
)

pytestmark = pytest.mark.django_db
LABEL = "source.repository"


@pytest.fixture(autouse=True)
def _roles(host: Any) -> None:  # noqa: F811
    ensure_roles()


def thread(pk: int, part: str = "messages") -> str:
    return f"/api/v1/mail/threads/{LABEL}/{pk}/{part}/"


def history(api: Any, pk: int) -> list[tuple[str, list[tuple[Any, ...]]]]:
    """Each entry, the newest first: who, and what changed."""
    rows = api.get(thread(pk)).json()["results"]
    return [
        (row["author"]["name"], [(c["label"], c["old"], c["new"]) for c in row["changes"]])
        for row in rows
    ]


def test_the_history_names_who_changed_what(world: Any, names: dict[str, str]) -> None:  # noqa: F811
    boss = api_of("boss")
    dev = api_of("dev", "developer", project=world.a1)
    names["db.example.com"] = PRIVATE_IP
    pk = add(dev, world.a1).json()["id"]
    assert dev.patch(of(pk), {"use": "submodule"}, format="json").status_code == 200
    moved = {"address": "git@db.example.com:x.git", "allow_internal": True}
    assert boss.patch(of(pk), moved, format="json").status_code == 200
    assert history(dev, pk) == [
        (
            "boss",
            [("Address", SSH, moved["address"]), ("Private address allowed", "No", "Yes")],
        ),
        ("dev", [("Use", "Main", "Submodule")]),
        ("dev", []),
    ]


def test_what_shiso_finds_out_and_the_keys_are_no_history(world: Any) -> None:  # noqa: F811
    boss = api_of("boss")
    pk = add(boss, world.a1).json()["id"]
    before = Message.objects.filter(model=LABEL).count()
    assert services.verify(pk) == "host_unknown"
    shown = boss.get(of(pk)).json()["offered_fingerprint"]
    confirm = boss.post(of(pk, "confirm_host"), {"fingerprint": shown}, format="json")
    assert confirm.status_code == 200
    assert services.verify(pk) == "works"
    assert boss.post(of(pk, "new_key"), {}, format="json").status_code == 200
    assert Message.objects.filter(model=LABEL).count() == before


def test_only_who_reads_the_repository_reads_and_writes_its_chatter(world: Any) -> None:  # noqa: F811
    theirs, ours = confirmed(world.b1), confirmed(world.a1)
    ann = api_of("ann", "developer", client=world.a)
    note = {"body": "the reason", "kind": "note"}
    assert ann.post(thread(ours.pk), note, format="json").status_code == 201
    assert ann.get(thread(ours.pk)).status_code == 200
    assert ann.get(thread(theirs.pk)).status_code == 404
    assert ann.post(thread(theirs.pk), note, format="json").status_code == 404
    assert ann.get(thread(theirs.pk, "followers")).status_code == 404
    assert not Message.objects.filter(record_id=str(theirs.pk), kind="note").exists()


def test_one_environment_does_not_open_the_notes_of_its_projects_repositories(  # noqa: F811
    world: Any,  # noqa: F811
) -> None:
    """As with the project's own notes: they may be about its other environments."""
    environment = world.a1.environments.first()
    row, boss = confirmed(world.a1), api_of("boss")
    one = api_of("one", "developer", environment=environment)
    whole = api_of("whole", "developer", project=world.a1)
    client = api_of("client", "developer", client=world.a)
    person = User.objects.get(username="one")
    clears = Role.objects.create(key="clears", name="Clears")
    RoleCapability.objects.create(role=clears, capability=MAIL_CLEAR_HISTORY, level="assigned")
    Grant.objects.create(user=person, role=clears, environment=environment)
    note = {"body": "the reason", "kind": "note"}
    told = boss.post(thread(row.pk), {**note, "mentions": [person.pk]}, format="json")
    assert told.status_code == 201
    assert not Notification.objects.filter(person=person).exists()
    shown = one.get(of(row.pk))
    assert shown.status_code == 200 and shown.json()["has_chatter"] is False
    assert "clear_history" not in shown.json()["actions"]
    cleared = one.post(of(row.pk, "clear_history"), {"count": 1}, format="json")
    assert cleared.status_code == 403
    for part in ("messages", "followers", "mentions", "attachments"):
        assert one.get(thread(row.pk, part)).status_code == 404, part
    assert one.post(thread(row.pk), note, format="json").status_code == 404
    assert one.post(thread(row.pk, "followers"), {}, format="json").status_code == 404
    offered = {p["username"] for p in boss.get(thread(row.pk, "mentions")).json()}
    assert "one" not in offered and {"whole", "client"} <= offered
    added = boss.post(thread(row.pk, "followers"), {"person": person.pk}, format="json")
    assert added.status_code == 400
    for api in (whole, client, boss):
        assert api.get(of(row.pk)).json()["has_chatter"] is True
        assert api.get(thread(row.pk)).status_code == 200


def test_the_chatter_goes_with_the_repository(world: Any) -> None:  # noqa: F811
    boss = api_of("boss")
    pk = add(boss, world.a1).json()["id"]
    assert Follower.objects.filter(model=LABEL, record_id=str(pk)).exists()
    assert boss.delete(of(pk)).status_code == 204
    assert not Message.objects.filter(model=LABEL).exists()
    assert not Follower.objects.filter(model=LABEL).exists()


def test_the_chatter_goes_with_the_modules_data(world: Any) -> None:  # noqa: F811
    """The numbers begin again with a new installation: a history that stayed would be read as the
    one of another client's repository."""
    boss = api_of("boss")
    pk = add(boss, world.a1).json()["id"]
    note = {"body": "a note", "kind": "note"}
    assert boss.post(thread(pk), note, format="json").status_code == 201
    project = {"model": "tenancy.project", "record_id": str(world.a1.pk)}
    kept = Message.objects.filter(**project).count()
    with connection.cursor() as cursor:  # in one transaction with the rows above
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    migrate_to_zero("source")
    assert Repository._meta.db_table not in connection.introspection.table_names()
    assert not Message.objects.filter(model=LABEL).exists()
    assert not Follower.objects.filter(model=LABEL).exists()
    assert kept and Message.objects.filter(**project).count() == kept


def test_clear_history_is_offered_to_who_holds_that_permission(world: Any) -> None:  # noqa: F811
    boss, dev = api_of("boss"), api_of("dev", "developer", project=world.a1)
    pk = add(dev, world.a1).json()["id"]
    assert boss.get(of(pk)).json()["actions"]["clear_history"] == {"allowed": True}
    assert "clear_history" not in dev.get(of(pk)).json()["actions"]
