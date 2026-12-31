"""A service account's record says what it is, gives it access like a person's does, and never calls
a token Active that the server refuses."""

from datetime import timedelta
from importlib import import_module
from typing import Any

import pytest
from django.apps import apps
from django.utils import timezone

from base.accounts import services
from base.accounts.authority import AuthorityContext
from base.accounts.models import ApiToken, Role, User
from base.tenancy.models import Client
from base.tests.invitations_grants_helpers import (
    api_as,
    make_admin,
    make_user,
    make_user_without_two_step,
    require_mfa_for,
)
from base.tests.model_urls import TOKENS, tokens_of
from base.tracking import track
from mail.models import Follower, Message
from mail.thread import check_tracked

pytestmark = pytest.mark.django_db

ACCOUNTS = "/api/v1/models/accounts.serviceaccount/"
GRANTS = "/api/v1/models/accounts.grant/"


@pytest.fixture
def admin() -> User:
    return make_admin()


@pytest.fixture
def owner() -> User:
    return make_user("owner")


def create(admin: User, owner: User) -> dict[str, Any]:
    made = api_as(admin).post(ACCOUNTS, {"name": "ci", "owner": owner.pk}, format="json")
    assert made.status_code == 201, made.content
    account: dict[str, Any] = made.json()
    return account


def token_row(admin: User, account: int) -> dict[str, Any]:
    row: dict[str, Any] = api_as(admin).get(tokens_of(account)).json()["results"][0]
    return row


def issued(admin: User, owner: User) -> int:
    account = create(admin, owner)["id"]
    made = api_as(admin).post(TOKENS, {"service_account": account}, format="json")
    assert made.status_code == 201, made.content
    return int(account)


def expire(account: int) -> None:
    ApiToken.objects.filter(service_account=account).update(
        expires_at=timezone.now() - timedelta(minutes=1)
    )


def revoke(account: int) -> None:
    ApiToken.objects.filter(service_account=account).update(revoked_at=timezone.now())


def deactivate(user_id: int) -> None:
    user = User.objects.get(pk=user_id)
    user.is_active = False
    user.save(update_fields=["is_active"])
    track(user, None)


@pytest.mark.parametrize(
    ("end", "status"),
    [
        (None, "Active"),
        ("revoke", "Revoked"),
        ("expire", "Expired"),
        ("account", "Account inactive"),
        ("owner", "Owner inactive"),
    ],
)
def test_a_token_says_why_the_server_would_refuse_it(admin, owner, end, status):
    account = issued(admin, owner)
    if end == "revoke":
        revoke(account)
    elif end == "expire":
        expire(account)
    elif end == "account":
        deactivate(account)
    elif end == "owner":
        deactivate(owner.pk)
    row = token_row(admin, account)
    assert row["status"] == status
    assert row["status_look"]["label"] == status
    assert row["status_look"]["tone"] == ("success" if status == "Active" else "neutral")


@pytest.mark.parametrize("method", ["patch", "put", "delete"])
def test_an_account_is_neither_edited_nor_deleted(admin, owner, method):
    account = create(admin, owner)["id"]
    other = make_user("other")
    ask = getattr(api_as(admin), method)
    answer = ask(f"{ACCOUNTS}{account}", {"name": "x", "owner": other.pk}, format="json")
    assert answer.status_code == 409, answer.content
    kept = User.objects.get(pk=account)
    assert (kept.username, kept.service_account_owner_id) == ("svc-ci", owner.pk)


def test_the_record_gives_access_and_never_more_than_the_owner_can_see(admin, owner):
    client = Client.objects.create(name="Acme", slug="acme")
    track(client, None)
    account = create(admin, owner)
    assert account["grants"] == []  # the block is drawn straight after the save
    url = f"{ACCOUNTS}{account['id']}"
    line = {"user": account["id"], "role": "developer", "client": client.pk}
    refused = api_as(admin).post(GRANTS, line, format="json")
    assert refused.status_code == 400, refused.content
    assert "The owner, owner, has no access to Acme." in refused.content.decode()
    mine = {**line, "user": owner.pk}
    assert api_as(admin).post(GRANTS, mine, format="json").status_code == 201
    given = api_as(admin).post(GRANTS, line, format="json")
    assert given.status_code == 201, given.content
    assert [g["role_name"] for g in api_as(admin).get(url).json()["grants"]] == ["Developer"]
    assert "grants" not in api_as(admin).get(ACCOUNTS).json()["results"][0]


def walk(node: dict[str, Any]) -> Any:
    yield node
    for child in node.get("children", []):
        yield from walk(child)


def test_the_screens_say_what_it_is_and_hold_its_access(admin):
    meta = api_as(admin).get("/api/v1/views/accounts.serviceaccount").json()
    about = (
        "An account for a script or another program, not for a person. It uses the API with a "
        "token. Saved with svc- in front; the name cannot be changed later."
    )
    assert meta["list"]["children"][0]["help"] == about
    assert meta["form"]["title_placeholder"] == "e.g. status-export"
    fields = {n["field"]: n for n in walk(meta["form"]) if n.get("field")}
    assert fields["name"]["help"] == about
    assert fields["owner"]["help"] == (
        "The account never does more than its owner, and nothing while the owner is deactivated "
        "or still has to set up two-step sign-in."
    )
    assert fields["grants"]["help"] == (
        "The account never gets more than its owner has: a role the owner lacks starts to work "
        "when the owner gets it.\nIt cannot run operations, manage repositories or read logs, "
        "whatever its role."
    )
    assert fields["grants"]["widget"] == "access"
    assert "permissions" not in fields


def test_a_tracked_field_of_a_proxy_with_its_own_history_is_checked(monkeypatch):
    from base.accounts.models import ServiceAccount

    monkeypatch.setattr(ServiceAccount, "tracked_fields", ("is_active", "first_name"))
    errors = [e for e in check_tracked() if e.obj == "accounts.ServiceAccount"]
    assert [e.msg.split("'")[1] for e in errors] == ["first_name"]


def test_messages_written_before_the_account_had_a_page_move_to_it(admin, owner):
    account = str(create(admin, owner)["id"])
    for record in (account, str(owner.pk)):
        Message.objects.create(model="accounts.user", record_id=record, kind="note", body="old")
        Follower.objects.create(model="accounts.user", record_id=record, person=admin)
    Follower.objects.create(model="accounts.serviceaccount", record_id=account, person=owner)
    module = import_module("mail.migrations.0004_service_account_history")
    module.move(apps, None)
    for table in (Message, Follower):
        assert not table.objects.filter(model="accounts.user", record_id=account).exists()
        assert table.objects.filter(model="accounts.serviceaccount", record_id=account).exists()
        assert table.objects.filter(model="accounts.user", record_id=str(owner.pk)).exists()


def make_client() -> Client:
    client = Client.objects.create(name="Acme", slug="acme")
    track(client, None)
    return client


def give(admin: User, user: User, role: str, client: Client) -> None:
    services.create_grant(admin, user, Role.objects.get(key=role), client)


def test_the_account_gets_exactly_the_owners_part_of_a_stronger_role(admin, owner):
    client = make_client()
    developer = make_user("developer")
    give(admin, developer, "developer", client)
    give(admin, owner, "functional_consultant", client)
    account = User.objects.get(pk=create(admin, owner)["id"])
    give(admin, account, "developer", client)
    role = AuthorityContext.for_user(developer).ranks
    mine = AuthorityContext.for_user(owner).ranks
    part = {key: min(rank, mine[key]) for key, rank in role.items() if key in mine}
    assert AuthorityContext.for_user(account).ranks == part != role
    give(admin, owner, "developer", client)  # the role wakes when the owner gets it
    assert AuthorityContext.for_user(account).ranks == role


def test_a_grant_refused_for_the_owners_two_step_sign_in_says_so(admin, owner):
    make_user_without_two_step(owner.username)
    client = make_client()
    give(admin, owner, "developer", client)
    require_mfa_for("administrator", "developer")
    account = create(admin, owner)["id"]
    line = {"user": account, "role": "developer", "client": client.pk}
    refused = api_as(admin).post(GRANTS, line, format="json")
    assert refused.status_code == 400, refused.content
    assert "has not set up two-step sign-in" in refused.content.decode()


def test_no_token_is_issued_for_an_account_whose_owner_is_inactive(admin, owner):
    account = create(admin, owner)["id"]
    deactivate(owner.pk)
    refused = api_as(admin).post(TOKENS, {"service_account": account}, format="json")
    assert refused.status_code == 400, refused.content
    assert "Reactivate the owner" in refused.content.decode()
    assert not ApiToken.objects.filter(service_account=account).exists()
