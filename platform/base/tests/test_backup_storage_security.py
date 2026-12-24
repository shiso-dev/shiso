"""Who sees and changes a destination, whom it may serve, and where its login may show."""

import json
from typing import Any

import pytest
from django.db import connection
from django.utils import timezone

from base.audit.models import AuditEvent, ServerError
from base.tests.authority_helpers import grant, make_user, world  # noqa: F401
from base.tests.backup_storage_helpers import (  # noqa: F401
    LIST,
    NAME,
    PRIVATE_IP,
    PUBLIC_IP,
    SECRET,
    add,
    names,
    of,
    storage,
)
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tests.m02_world import ensure_roles
from base.vault.models import Secret

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _roles(names: Any) -> None:  # noqa: F811
    ensure_roles()


@pytest.fixture
def boss() -> Any:
    return api_as(make_admin("boss"))


def person(name: str, role: str = "developer", **scope: Any) -> Any:
    user = make_user(name)
    grant(user, role, **scope)
    return api_as(user)


def made(api: Any, **more: Any) -> int:
    answer = add(api, **more)
    assert answer.status_code == 201, answer.content
    return int(answer.json()["id"])


def everything_stored() -> str:
    """The text of every table but the vault's own."""
    found = []
    with connection.cursor() as cursor:
        for table in connection.introspection.table_names(cursor):
            if table != Secret._meta.db_table:
                cursor.execute(f'SELECT t::text FROM "{table}" t')  # noqa: S608
                found += [row[0] for row in cursor.fetchall()]
    return "\n".join(found)


# one client's person sees nothing of another's ---------------------------------------------------


def test_another_clients_destination_does_not_exist(world: Any, boss: Any) -> None:  # noqa: F811
    ours = made(boss, name="Store of A", client=world.a.pk)
    theirs = made(boss, name="Store of Zeta", client=world.b.pk, bucket="zeta-bucket")
    ann = person("ann", client=world.a)
    assert ann.get(of(ours)).status_code == 200  # the route is there
    assert [row["id"] for row in ann.get(LIST).json()["results"]] == [ours]
    calls = [
        ann.get(of(theirs)),
        ann.patch(of(theirs), {"name": "x"}, format="json"),
        ann.delete(of(theirs)),
        ann.post(of(theirs, "test"), {}, format="json"),
        ann.post(of(theirs, "archive"), {}, format="json"),
    ]
    assert [answer.status_code for answer in calls] == [404] * 5
    for query in ("search=zeta", f"client={world.b.pk}", "ordering=name", "bucket=zeta-bucket"):
        assert "eta" not in ann.get(f"{LIST}?{query}").content.decode()


def test_a_shared_destination_shows_its_name_and_not_where_it_is(world: Any, boss: Any) -> None:  # noqa: F811
    shared = made(boss, name="Everybody", bucket="hidden-bucket")
    row = person("ann", client=world.a).get(of(shared))
    assert row.status_code == 200
    assert row.json()["name"] == "Everybody" and row.json()["protection"] == "changeable"
    for secret in ("hidden-bucket", NAME, "AKIDEXAMPLE", "odoo"):
        assert secret not in row.content.decode()
    ann = person("eve", client=world.a)
    for query in ("search=hidden", "search=AKID", "ordering=bucket"):  # no guessing either
        listed = ann.get(f"{LIST}?{query}")
        assert "hidden" not in listed.content.decode()
        assert query == "ordering=bucket" or listed.json()["count"] == 0


def test_only_an_administrator_writes(world: Any, boss: Any) -> None:  # noqa: F811
    pk = made(boss, client=world.a.pk)
    for role in ("developer", "operations"):
        who = person(role, role, client=world.a)
        calls = [
            add(who, name="Mine", client=world.a.pk),
            who.patch(of(pk), {"name": "x"}, format="json"),
            who.post(of(pk, "test"), {}, format="json"),
            who.post(of(pk, "archive"), {}, format="json"),
            who.delete(of(pk)),
        ]
        assert [answer.status_code for answer in calls] == [403] * 5


def test_an_environment_is_never_given_another_clients_destination(world: Any, boss: Any) -> None:  # noqa: F811
    from base.backup_storage.models import Destination
    from base.backup_storage.services import destinations_for, usable_by

    a, b = made(boss, name="A", client=world.a.pk), made(boss, name="B", client=world.b.pk)
    shared = made(boss, name="Shared")
    env_a, env_b = world.envs["A1-prod"], world.envs["B1-prod"]

    def ids(rows: Any) -> set[int]:
        return {row.pk for row in rows}

    assert ids(destinations_for(env_a)) == {a}
    assert ids(destinations_for(env_b)) == {b}
    assert ids(usable_by(None)) == set()  # what a value for everybody may name
    Destination.objects.filter(pk=shared).update(
        protection="unchangeable", protection_seen_at=timezone.now()
    )
    assert ids(destinations_for(env_a)) == {a, shared}
    assert ids(usable_by(None)) == {shared}
    Destination.objects.filter(pk__in=[a, shared]).update(active=False)
    assert ids(destinations_for(env_a)) == set()


def test_a_shared_destination_without_proof_says_why_it_serves_nobody(boss: Any) -> None:
    row = boss.get(of(made(boss))).json()
    assert row["protection"] == "changeable"
    assert "proven" in row["unused_because"] and "Not tested yet" in row["protection_reason"]
    local = {"name": "Disk", "kind": "local", "folder": "/srv/backups"}
    disk = boss.post(LIST, local, format="json")
    assert disk.status_code == 201, disk.content
    assert disk.json()["protection"] == "same_server" and disk.json()["unused_because"]


# the login shows nowhere -------------------------------------------------------------------------


@pytest.mark.parametrize("refuses", ["", "SignatureDoesNotMatch"])
def test_the_login_shows_nowhere(
    world: Any,  # noqa: F811
    boss: Any,
    storage: Any,  # noqa: F811
    caplog: Any,
    refuses: str,
    django_capture_on_commit_callbacks: Any,
) -> None:
    """Also when the storage repeats what it was sent."""
    storage.refuses = refuses
    with django_capture_on_commit_callbacks(execute=True):
        first = add(boss, client=world.a.pk)
    assert first.status_code == 201, first.content
    pk = first.json()["id"]
    answers = [
        first,
        boss.get(of(pk)),
        boss.get(LIST),
        boss.patch(of(pk), {"name": "Renamed"}, format="json"),
        boss.post(of(pk, "test"), {}, format="json"),
        boss.get("/api/v1/models/vault.secret/"),
        boss.get("/api/v1/models/audit.auditevent/"),
    ]
    assert all(answer.status_code in (200, 201) for answer in answers)
    assert answers[4].json()["ok"] is (not refuses)
    assert storage.asked and answers[1].json()["has_secret"] is True
    text = "\n".join(b"".join(answer).decode(errors="replace") for answer in answers)
    text += everything_stored() + caplog.text
    assert SECRET not in text and "AWS4" not in text
    assert "base.destination" not in b"".join(answers[5]).decode()
    assert Secret.objects.filter(name=f"shiso:base.destination.{pk}").exists()


def test_an_error_names_no_login(boss: Any, monkeypatch: Any) -> None:
    from base.vault import services as vault

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the vault does not answer")

    boss.raise_request_exception = False
    monkeypatch.setattr(vault, "store", broken)
    answer = add(boss)
    assert answer.status_code == 500
    stored = json.dumps([str(row.__dict__) for row in ServerError.objects.all()])
    assert SECRET not in stored + answer.content.decode()
    assert boss.get(LIST).json()["count"] == 0  # no destination without its login


def test_the_name_of_the_login_is_closed_on_the_secrets_screen(boss: Any) -> None:
    pk = made(boss)
    secret = Secret.objects.get(name=f"shiso:base.destination.{pk}")
    url = f"/api/v1/models/vault.secret/{secret.pk}"
    assert boss.get(url).status_code == 404
    assert boss.patch(url, {"value": "x"}, format="json").status_code == 404
    assert boss.delete(url).status_code == 404
    taken = {"name": secret.name, "value": "x"}
    assert boss.post("/api/v1/models/vault.secret/", taken, format="json").status_code == 400


@pytest.mark.parametrize(
    "change", [{"endpoint": "https://other.example.com"}, {"access_key_id": "AKIDOTHER"}]
)
def test_a_new_place_does_not_take_the_stored_login_along(boss: Any, change: Any) -> None:
    pk = made(boss)
    refused = boss.patch(of(pk), change, format="json")
    assert refused.status_code == 400 and "secret_key" in refused.json()
    again = boss.patch(of(pk), {**change, "secret_key": "another"}, format="json")
    assert again.status_code == 200, again.content
    assert boss.patch(of(pk), {"name": "Only the name"}, format="json").status_code == 200


def test_the_login_goes_with_its_destination(boss: Any) -> None:
    pk = made(boss)
    assert boss.delete(of(pk)).status_code == 204
    assert not Secret.objects.filter(name__contains="base.destination").exists()


# the address -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://storage.example.com",
        "storage.example.com",
        "https://user:pw@storage.example.com",
        "https://storage.example.com/path",
        "https://storage.example.com?x=1",
        "https://169.254.169.254",
        "https://127.0.0.1",
        "https://127.1",
        "https://2130706433",
        "https://0x7f000001",
        "https://0.0.0.0",
        "https://[::1]",
        "https://[::ffff:10.0.0.1]",
        "https://[fe80::1]",
        "https://localhost",
        "https://storage.example.com:0",
        "https://storage.example.com:99999",
        "https://",
        "https://storage.example.com\r\nX: y",
    ],
)
def test_an_address_of_this_machine_or_without_tls_is_refused(
    boss: Any,
    names: Any,  # noqa: F811
    endpoint: str,
) -> None:
    names["localhost"] = "127.0.0.1"
    for tick in (False, True):  # whoever allows a private one
        answer = add(boss, endpoint=endpoint, allow_private=tick)
        assert answer.status_code == 400 and "endpoint" in answer.json()
    assert not Secret.objects.filter(name__contains="base.destination").exists()


@pytest.mark.parametrize("found", [PRIVATE_IP, (PUBLIC_IP, PRIVATE_IP)])
def test_a_private_address_needs_the_tick_which_is_audited(
    boss: Any,
    names: Any,  # noqa: F811
    found: Any,
) -> None:
    names[NAME] = found
    assert add(boss).status_code == 400
    pk = made(boss, allow_private=True)
    event = AuditEvent.objects.get(action="destination.created")
    assert "allow_private" in event.detail["fields"]
    assert boss.patch(of(pk), {"allow_private": False}, format="json").status_code == 400


def test_a_name_that_changes_its_answer_reaches_nothing_inside(
    boss: Any,
    names: Any,  # noqa: F811
    storage: Any,  # noqa: F811
) -> None:
    pk = made(boss)
    names[NAME] = PRIVATE_IP
    answer = boss.post(of(pk, "test"), {}, format="json").json()
    assert answer["ok"] is False and "private" in answer["result"]
    assert storage.connected == [] and storage.asked == []
    names[NAME] = [PUBLIC_IP, PRIVATE_IP]  # asked once, and that same address is used
    boss.post(of(pk, "test"), {}, format="json")
    assert set(storage.connected) == {PUBLIC_IP} and names[NAME] == [PRIVATE_IP]


def test_the_local_kind_is_never_touched_from_here(boss: Any, tmp_path: Any, storage: Any) -> None:  # noqa: F811
    local = {"name": "Disk", "kind": "local", "folder": str(tmp_path / "copies")}
    made_ = boss.post(LIST, local, format="json")
    assert made_.status_code == 201, made_.content
    answer = boss.post(of(made_.json()["id"], "test"), {}, format="json")
    assert answer.status_code == 409 and "server" in answer.content.decode()
    assert not (tmp_path / "copies").exists() and not storage.asked
    for folder in ("relative", "/", "/a/../etc", "/a//b", "/a\nb", ""):
        bad = boss.post(LIST, {**local, "name": "x", "folder": folder}, format="json")
        assert bad.status_code == 400, folder
