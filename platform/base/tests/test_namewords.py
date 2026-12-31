"""A taken name says so in plain words, at its field (packet namewords)."""

import threading
import time
from typing import Any

import pytest
from django.db import connection, models, transaction
from rest_framework.validators import UniqueTogetherValidator, UniqueValidator

from base.accounts.models import User
from base.tenancy.models import Client, ClientContact, Environment, Project
from base.unique_words import word_unique_rules
from base.view_engine import access
from base.view_engine.registry import VIEWSETS

from .authority_helpers import world as world
from .invitations_grants_helpers import api_as, make_admin
from .permission_surface_helpers import principal

pytestmark = pytest.mark.django_db
BASE = "/api/v1/models"
CLIENT_TAKEN = "A client with this name already exists."
PROJECT_TAKEN = "This client already has a project with this name."
ENVIRONMENT_TAKEN = "This project already has an environment with this name."
CONTACT_TAKEN = "This client already has a contact with this email."


@pytest.fixture
def boss(world: Any) -> Any:
    return api_as(make_admin("namewords-admin"))


def writable_models() -> list[tuple[str, Any]]:
    """Every model a person can create or change through the engine, with its write serializer."""
    found = []
    for label, view in sorted(VIEWSETS.items()):
        rows = access.load().rows.get(access.canonical(label), ())
        if not any({"create", "write"} & set(row.flags) for row in rows):
            continue
        serializer = view.api.write_serializer or view.api.detail_serializer
        if getattr(getattr(serializer, "Meta", None), "model", None):
            found.append((label, view))
    return found


def writable(serializer: Any) -> set[str]:
    return {field.source for field in serializer.fields.values() if not field.read_only}


def test_every_unique_rule_a_person_can_break_has_its_own_sentence() -> None:
    silent = []
    for label, view in writable_models():
        serializer = (view.api.write_serializer or view.api.detail_serializer)()
        model = serializer.Meta.model
        for rule in model._meta.constraints:
            if not isinstance(rule, models.UniqueConstraint) or model._meta.pk.name in rule.fields:
                continue
            default = rule.default_violation_error_message
            if set(rule.fields) & writable(serializer) and (
                rule.violation_error_message == default
            ):
                silent.append(f"{label}: {rule.name}")
    assert not silent


def test_no_serializer_of_the_engine_answers_in_technical_words() -> None:
    said = []
    for label, view in writable_models():
        serializer = (view.api.write_serializer or view.api.detail_serializer)()
        word_unique_rules(serializer)
        for validator in serializer.validators:
            inner = getattr(validator, "rule", validator)
            if isinstance(inner, UniqueTogetherValidator):
                said.append((label, str(inner.message)))
        for field in serializer.fields.values():
            said += [
                (label, str(v.message)) for v in field.validators if isinstance(v, UniqueValidator)
            ]
    assert said
    technical = ("unique set", "Constraint", "with this name already exists.", "%(")
    wrong = [
        (label, words)
        for label, words in said
        if any(part in words for part in technical[:2] + technical[3:])
        or not words.startswith(("A ", "An ", "This ", "You "))
    ]
    assert not wrong


def test_an_environment(world: Any, boss: Any) -> None:
    body = {"name": "A1-stg", "project": world.a1.pk, "kind": "staging"}
    created = boss.post(f"{BASE}/tenancy.environment/", body, format="json")
    assert (created.status_code, created.json()) == (400, {"name": [ENVIRONMENT_TAKEN]})
    other = world.envs["A1-prod"].pk
    renamed = boss.patch(f"{BASE}/tenancy.environment/{other}", {"name": "A1-stg"}, format="json")
    assert (renamed.status_code, renamed.json()) == (400, {"name": [ENVIRONMENT_TAKEN]})


def test_a_project_and_a_client(world: Any, boss: Any) -> None:
    body = {"name": "A1", "client": world.a.pk}
    taken = boss.post(f"{BASE}/tenancy.project/", body, format="json")
    assert (taken.status_code, taken.json()) == (400, {"name": [PROJECT_TAKEN]})
    renamed = boss.patch(f"{BASE}/tenancy.project/{world.a2.pk}", {"name": "A1"}, format="json")
    assert (renamed.status_code, renamed.json()) == (400, {"name": [PROJECT_TAKEN]})
    client = boss.post(f"{BASE}/tenancy.client/", {"name": "A", "slug": "other"}, format="json")
    assert (client.status_code, client.json()) == (400, {"name": [CLIENT_TAKEN]})
    slug = boss.post(f"{BASE}/tenancy.client/", {"name": "New", "slug": "a"}, format="json")
    assert slug.json() == {"slug": ["A client already uses this short name."]}


def test_a_contact(world: Any, boss: Any) -> None:
    line = {"name": "Ada", "email": "ada@example.com"}
    url = f"{BASE}/tenancy.client/{world.a.pk}"
    twice = boss.patch(url, {"contacts": [line, line]}, format="json")
    assert twice.status_code == 400
    assert twice.json() == {"contacts": [{}, {"email": [CONTACT_TAKEN]}]}


def test_two_contacts_that_swap_emails_are_not_an_error_of_the_clients_email(
    world: Any, boss: Any
) -> None:
    ada, bob = (
        ClientContact.objects.create(client=world.a, name=n, email=f"{n}@example.com")
        for n in ("ada", "bob")
    )
    lines = [
        {"id": ada.pk, "name": "ada", "email": bob.email},
        {"id": bob.pk, "name": "bob", "email": ada.email},
    ]
    swapped = boss.patch(f"{BASE}/tenancy.client/{world.a.pk}", {"contacts": lines}, format="json")
    assert (swapped.status_code, swapped.json()) == (400, {"non_field_errors": [CONTACT_TAKEN]})


def test_a_secret_and_a_backup_destination(boss: Any, tmp_path: Any) -> None:
    secret = {"name": "hook", "value": "x"}
    assert boss.post(f"{BASE}/vault.secret/", secret, format="json").status_code == 201
    again = boss.post(f"{BASE}/vault.secret/", secret, format="json")
    said = {"name": ["A secret with this name already exists."]}
    assert (again.status_code, again.json()) == (400, said)
    disk = {"name": "Disk", "kind": "local", "folder": str(tmp_path / "copies")}
    assert boss.post(f"{BASE}/backup_storage.destination/", disk, format="json").status_code == 201
    again = boss.post(f"{BASE}/backup_storage.destination/", disk, format="json")
    said = {"name": ["A destination with this name already exists."]}
    assert (again.status_code, again.json()) == (400, said)


def at_the_same_moment(make: Any, request: Any) -> Any:
    """`make` writes on a second connection and commits only when `request` waits for it."""
    written = threading.Event()
    made: list[Any] = []

    def waits() -> bool:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' "
                "AND datname = current_database()"
            )
            return bool(cursor.fetchone()[0])

    def other() -> None:
        try:
            with transaction.atomic():
                made.extend(make())
                written.set()
                for _ in range(600):
                    if waits():
                        break
                    time.sleep(0.05)
        finally:
            connection.close()

    def remove() -> None:
        try:
            for row in reversed(made):
                type(row)._base_manager.filter(pk=row.pk).delete()
        finally:
            connection.close()

    thread = threading.Thread(target=other)
    thread.start()
    assert written.wait(30)
    try:
        response = request()
    finally:
        thread.join(60)
        cleaner = threading.Thread(target=remove)
        cleaner.start()
        cleaner.join(60)
    return response


@pytest.mark.parametrize("headers", [{}, {"HTTP_IDEMPOTENCY_KEY": "race-1"}])
def test_two_people_save_the_same_client_name_at_once(boss: Any, headers: dict[str, str]) -> None:
    body = {"name": "Racer", "slug": "racer"}
    answer = at_the_same_moment(
        lambda: [Client.objects.create(name="Racer", slug="racer-first")],
        lambda: boss.post(f"{BASE}/tenancy.client/", body, format="json", **headers),
    )
    assert (answer.status_code, answer.json()) == (400, {"name": [CLIENT_TAKEN]})


def test_two_people_save_the_same_project_name_at_once(boss: Any) -> None:
    client: list[Client] = []

    def other_client() -> None:
        try:
            client.append(Client.objects.create(name="Twin", slug="twin"))
        finally:
            connection.close()

    first = threading.Thread(target=other_client)  # committed, so both connections see it
    first.start()
    first.join(30)
    try:
        answer = at_the_same_moment(
            lambda: [Project.objects.create(client=client[0], name="Racer")],
            lambda: boss.post(
                f"{BASE}/tenancy.project/",
                {"name": "Racer", "client": client[0].pk},
                format="json",
            ),
        )
    finally:

        def remove_client() -> None:
            try:
                Client.objects.filter(pk=client[0].pk).delete()
            finally:
                connection.close()

        last = threading.Thread(target=remove_client)
        last.start()
        last.join(30)
    assert (answer.status_code, answer.json()) == (400, {"name": [PROJECT_TAKEN]})


def test_a_taken_name_out_of_sight_says_nothing_more(world: Any) -> None:
    """A developer at client A: another client is unknown, and its names are not told."""
    api = api_as(principal(world, "developer"))
    body = {"name": "B1", "client": world.b.pk}
    hidden = api.post(f"{BASE}/tenancy.project/", body, format="json")
    assert "already" not in hidden.content.decode()
    other = {"name": "B1-stg", "project": world.b1.pk, "kind": "staging"}
    hidden = api.post(f"{BASE}/tenancy.environment/", other, format="json")
    assert "already" not in hidden.content.decode()
    Environment.objects.filter(pk=world.envs["B1-stg"].pk).update(name="Elsewhere")
    mine = api.patch(
        f"{BASE}/tenancy.environment/{world.envs['A1-stg'].pk}",
        {"name": "Elsewhere"},
        format="json",
    )
    assert "already" not in mine.content.decode()


def test_a_taken_username_says_person(boss: Any) -> None:
    url = f"{BASE}/accounts.user/"
    said = {"username": ["A person with this username already exists."]}
    body = {"username": "ada", "email": "ada@example.com"}
    assert boss.post(url, body, format="json").status_code == 201
    again = boss.post(url, body, format="json")
    assert (again.status_code, again.json()) == (400, said)
    other = boss.post(url, {**body, "username": "bob"}, format="json")
    renamed = boss.patch(f"{url}{other.json()['id']}", {"username": "ada"}, format="json")
    assert (renamed.status_code, renamed.json()) == (400, said)


def test_a_taken_service_account_name_is_not_called_a_person(boss: Any) -> None:
    owner = User.objects.get(username="namewords-admin")
    accounts = f"{BASE}/accounts.serviceaccount/"
    body = {"name": "ci", "owner": owner.pk}
    assert boss.post(accounts, body, format="json").status_code == 201
    again = boss.post(accounts, body, format="json")
    said = {"name": ["A service account with this name already exists."]}
    assert (again.status_code, again.json()) == (400, said)
