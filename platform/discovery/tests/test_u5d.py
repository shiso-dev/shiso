"""U5d (decision 0134): the client-user role is gone; its accounts became client contacts."""

import importlib
import json
import re
from pathlib import Path
from typing import Any

import pytest
from django.apps import apps as django_apps
from django.contrib.auth.hashers import make_password
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import Client as WebClient

from base.accounts.models import Grant, Role, RoleCapability, User
from base.accounts.services import system_actor
from base.tenancy.models import ClientContact
from base.tests.invitations_grants_helpers import api_as, make_user
from base.tests.list_endpoints_helpers import endpoint, rows
from base.tests.m02_world import MODEL_BACKEND
from base.tests.setup_admin_helpers import GOOD_PASSWORD as PASSWORD
from mail.thread import unclaimed

from .m02_world import world as world


def _to_latest() -> None:
    """Every app back to its newest migration, so later tests on this worker see every table."""
    executor = MigrationExecutor(connection)
    executor.migrate(executor.loader.graph.leaf_nodes())


pytestmark = pytest.mark.django_db
MIGRATION = "base.accounts.migrations.0014_client_users_become_contacts"
ROOT = Path(__file__).resolve().parents[3]


def add_client_user_role(role_model: Any, capability_model: Any) -> Any:
    role = role_model.objects.create(key="client_user", name="Client user")
    capability_model.objects.create(role=role, capability="view_inventory", level="own", note="")
    return role


@pytest.mark.django_db(transaction=True)
def test_migration_turns_client_users_into_contacts_and_keeps_staff_grants():
    executor = MigrationExecutor(connection)
    before = [("accounts", "0013_idempotency_record"), ("tenancy", "0004_clientcontact")]
    executor.migrate(before)  # runs 0014 backwards (and U6f's client columns)
    old = executor.loader.project_state(before).apps
    Role, Capability, Grant_, User_ = (old.get_model("accounts", n) for n in (
        "Role", "RoleCapability", "Grant", "User"))  # fmt: skip
    Client_ = old.get_model("tenancy", "Client")
    client_user = add_client_user_role(Role, Capability)
    developer = Role.objects.get(key="developer")
    a, b = (
        Client_.objects.create(name="Acme", slug="acme"),
        Client_.objects.create(name="B", slug="b"),
    )
    only = User_.objects.create(
        username="only",
        first_name="Olga",
        last_name="Ng",
        email="o@x.test",
        password=make_password("secret"),
    )
    for client in (a, b):
        Grant_.objects.create(user=only, role=client_user, client=client)
    mixed = User_.objects.create(username="mixed", email="m@x.test")
    Grant_.objects.create(user=mixed, role=client_user, client=a)
    Grant_.objects.create(user=mixed, role=developer, client=a)
    _to_latest()

    assert not Role.objects.filter(key="client_user").exists()
    assert not RoleCapability.objects.filter(role__key="client_user").exists()
    only = User.objects.get(username="only")
    assert (only.is_active, only.has_usable_password()) == (False, False)
    assert not Grant.objects.filter(user=only).exists()
    assert sorted(
        ClientContact.objects.filter(email="o@x.test").values_list("client__name", "name")
    ) == [
        ("Acme", "Olga Ng"),
        ("B", "Olga Ng"),
    ]
    mixed = User.objects.get(username="mixed")
    assert mixed.is_active
    assert list(Grant.objects.filter(user=mixed).values_list("role__key", flat=True)) == [
        "developer"
    ]
    assert not ClientContact.objects.filter(email="m@x.test").exists()
    MigrationExecutor(connection).migrate(
        [("accounts", "0013_idempotency_record")]
    )  # back: no error
    _to_latest()


def test_a_former_client_user_cannot_sign_in(world):
    role = add_client_user_role(Role, RoleCapability)
    user = make_user("former-client")
    Grant.objects.create(user=user, role=role, client_id=world.a.client["id"])
    importlib.import_module(MIGRATION).convert(django_apps, None)
    for held in unclaimed():  # real models here: the system made the change
        held.claim(system_actor())
    user.refresh_from_db()
    assert not user.is_active
    web = WebClient()
    response = web.post("/accounts/login/", {"login": user.username, "password": PASSWORD})
    assert response.status_code == 200 and "_auth_user_id" not in web.session
    assert ClientContact.objects.filter(client_id=world.a.client["id"], email=user.email).exists()


def test_no_role_row_or_wording_for_client_users_survives(world):
    assert not Role.objects.filter(key="client_user").exists()
    banned = re.compile(r"client_user|own environments|Your environments|Your project", re.I)
    hits = [
        str(path.relative_to(ROOT))
        for base in ("platform", "web/src")
        for path in (ROOT / base).rglob("*")
        if path.suffix in {".py", ".ts", ".tsx"}
        and "tests" not in path.parts
        and "migrations" not in path.parts
        and "node_modules" not in path.parts
        and not path.name.endswith(".test.tsx")
        and banned.search(path.read_text(encoding="utf-8"))
    ]
    assert hits == []


def test_contacts_are_unique_per_client_and_email(world):
    from django.db import IntegrityError, transaction

    from base.tenancy.models import Client

    client = Client.objects.get(pk=world.a.client["id"])
    ClientContact.objects.create(client=client, name="One", email="c@x.test")
    with pytest.raises(IntegrityError), transaction.atomic():
        ClientContact.objects.create(client=client, name="Two", email="c@x.test")


def test_a_client_scoped_consultant_sees_no_other_clients_names(world):
    user = make_user("scoped-consultant")
    Grant.objects.create(
        user=user,
        role=Role.objects.get(key="functional_consultant"),
        client_id=world.a.client["id"],
    )
    api = api_as(user)
    for kind in ("clients", "projects", "environments", "resources", "relations", "proposals",
                 "operations"):  # fmt: skip
        listed = rows(api, endpoint(kind, world))
        assert world.marker not in json.dumps(listed), kind
        assert rows(api, endpoint(kind, world), {"search": world.marker})["count"] == 0, kind
    for query in (world.marker, world.b.client["name"], world.b.project["name"]):
        response = api.get("/api/v1/search", {"q": query})
        assert response.status_code == 200 and response.json() == {"results": []}
    assert world.marker not in json.dumps(api.get("/api/v1/navigation?version=2").json())
    web = WebClient()
    web.force_login(user, backend=MODEL_BACKEND)
    for path in ("/projects", "/environments", "/operations"):
        page = web.get(path)
        assert page.status_code == 200 and world.marker not in page.content.decode(), path


def test_portal_base_wording_is_kept_and_tested_directly():
    """Decision 0134: no SHISO user reaches the client wording; a portal user will."""
    from fleet.operations.actions import ACTIONS

    echo = ACTIONS["noop.echo"]
    assert echo.heading(["Acme"]) == "Echo test on Acme"
    assert echo.heading(["Acme"], client=True) == "Test request on Acme"
