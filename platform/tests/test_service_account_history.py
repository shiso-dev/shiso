"""A record's history says who gave access and who issued or revoked a token, and the service
account pages say what still works."""

from datetime import timedelta
from io import StringIO
from typing import Any

import pytest
from django.core.management import call_command
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from base.accounts import services
from base.accounts.models import ApiToken, Grant, Role, ServiceAccount, User
from base.audit.models import AuditEvent
from base.tenancy.models import Client, Project
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.tests.model_urls import TOKENS
from base.tracking import track
from mail.models import Message

pytestmark = pytest.mark.django_db

ACCOUNTS = "/api/v1/models/accounts.serviceaccount/"
GRANTS = "/api/v1/models/accounts.grant/"
INACTIVE_OWNER = "Owner inactive"


@pytest.fixture
def admin() -> User:
    return make_admin()


@pytest.fixture
def owner() -> User:
    return make_user("walk-owner")


@pytest.fixture
def client() -> Client:
    made = Client.objects.create(name="Acme", slug="acme")
    track(made, None)
    return made


def role(key: str = "developer") -> Role:
    return Role.objects.get(key=key)


def account_of(admin: User, owner: User, name: str = "ci") -> User:
    return services.create_service_account(admin, owner, name)


def inactive(user: User) -> None:
    user.is_active = False
    user.save(update_fields=["is_active"])
    track(user, None)


def history(admin: User, model: str, pk: int) -> list[dict[str, Any]]:
    """The record's lines, oldest first, without its "Created"."""
    answer = api_as(admin).get(f"/api/v1/mail/threads/{model}/{pk}/messages/")
    assert answer.status_code == 200, answer.content
    return [m for m in answer.json()["results"][::-1] if not m["created"]]


def said(admin: User, account: User) -> list[str]:
    return [m["body"] for m in history(admin, "accounts.serviceaccount", account.pk)]


def test_access_and_tokens_each_write_one_line_with_who_did_it(admin, owner, client):
    services.create_grant(admin, owner, role(), client)
    account = account_of(admin, owner)
    grant = services.create_grant(admin, account, role(), client)
    token, raw = services.issue_api_token(admin, account)
    services.revoke_api_token(admin, token)
    services.revoke_grant(admin, grant)
    until = f"{token.expires_at.day} {token.expires_at:%b %Y}"
    assert said(admin, account) == [
        "Developer on Acme (client) granted",
        f"Token {token.prefix}… issued, works until {until}",
        f"Token {token.prefix}… revoked",
        "Developer on Acme (client) revoked",
    ]
    lines = history(admin, "accounts.serviceaccount", account.pk)
    assert {(m["author"]["username"], m["kind"], m["can_edit"]) for m in lines} == {
        (admin.username, "tracking", False)
    }
    secret = raw.split("_", 2)[2]
    assert not any(secret[:4] in m.body for m in Message.objects.all())
    assert not Message.objects.filter(model="accounts.user", record_id=str(account.pk)).exists()


def test_a_persons_history_says_the_access_too(admin, owner, client):
    grant = services.create_grant(admin, owner, role(), client)
    services.revoke_grant(admin, grant)
    assert [m["body"] for m in history(admin, "accounts.user", owner.pk)] == [
        "Developer on Acme (client) granted",
        "Developer on Acme (client) revoked",
    ]


def test_the_history_says_until_when_access_was_given(admin, owner, client):
    until = timezone.now() + timedelta(days=30)
    services.create_grant(admin, owner, role(), client, expires_at=until)
    day = timezone.localtime(until)
    assert [m["body"] for m in history(admin, "accounts.user", owner.pk)] == [
        f"Developer on Acme (client) granted, until {day.day} {day:%b %Y}"
    ]


def test_a_name_with_a_line_break_stays_on_one_line(admin, owner, client):
    Client.objects.filter(pk=client.pk).update(name="Acme\nNorth")
    client.refresh_from_db()
    services.create_grant(admin, owner, role(), client)
    assert [m["body"] for m in history(admin, "accounts.user", owner.pk)] == [
        "Developer on Acme North (client) granted"
    ]


def test_the_first_administrators_access_is_in_their_history():
    call_command("setup_admin", username="first", email="first@example.com", stdout=StringIO())
    first = User.objects.get(username="first")
    bodies = Message.objects.filter(model="accounts.user", record_id=str(first.pk))
    assert "Administrator granted" in [m.body for m in bodies]


@pytest.mark.parametrize("end", ["revoked", "expired", "account"])
def test_revoking_a_dead_token_changes_nothing(admin, owner, end):
    account = account_of(admin, owner)
    token, _ = services.issue_api_token(admin, account)
    if end == "revoked":
        services.revoke_api_token(admin, token)
    elif end == "expired":
        ApiToken.objects.filter(pk=token.pk).update(expires_at=timezone.now())
    else:
        inactive(account)
    token = ApiToken.objects.get(pk=token.pk)
    before = (token.status, token.revoked_at, Message.objects.count(), AuditEvent.objects.count())
    assert api_as(admin).delete(f"{TOKENS}{token.pk}").status_code == 204
    token = ApiToken.objects.get(pk=token.pk)
    after = (token.status, token.revoked_at, Message.objects.count(), AuditEvent.objects.count())
    assert after == before


def test_a_token_of_an_inactive_owner_is_still_revoked(admin, owner):
    token, _ = services.issue_api_token(admin, account_of(admin, owner))
    inactive(owner)
    assert api_as(admin).delete(f"{TOKENS}{token.pk}").status_code == 204
    assert ApiToken.objects.get(pk=token.pk).status == "Revoked"


def test_an_inactive_account_is_given_no_access(admin, owner, client):
    services.create_grant(admin, owner, role(), client)
    account = account_of(admin, owner)
    services.deactivate_service_account(admin, account)
    line = {"user": account.pk, "role": "developer", "client": client.pk}
    refused = api_as(admin).post(GRANTS, line, format="json")
    assert refused.status_code == 400, refused.content
    assert "An inactive service account cannot be given access." in refused.content.decode()
    assert not Grant.objects.filter(user=account.pk).exists()


def test_a_refused_grant_names_the_owner_and_what_to_do(admin, owner, client):
    account = account_of(admin, owner)
    line = {"user": account.pk, "role": "developer", "client": client.pk}
    refused = api_as(admin).post(GRANTS, line, format="json")
    assert refused.status_code == 400, refused.content
    assert (
        "The owner, walk-owner, has no access to Acme. Give the owner access there first, or "
        "choose something the owner can see."
    ) in refused.content.decode()


def row_of(admin: User, account: User) -> dict[str, Any]:
    rows = api_as(admin).get(ACCOUNTS).json()["results"]
    return next(row for row in rows if row["id"] == account.pk)


def test_expired_access_is_marked_and_not_listed_as_access(admin, owner, client):
    services.create_grant(admin, owner, role(), client)
    account = account_of(admin, owner)
    assert row_of(admin, account)["access"] == "No access"
    grant = services.create_grant(admin, account, role(), client)
    assert row_of(admin, account)["access"] == "Developer on Acme (client)"
    url = f"{ACCOUNTS}{account.pk}"
    assert api_as(admin).get(url).json()["grants"][0]["expired"] is False
    Grant.objects.filter(pk=grant.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
    assert row_of(admin, account)["access"] == "No access"
    assert api_as(admin).get(url).json()["grants"][0]["expired"] is True


def test_the_list_reads_the_access_of_all_accounts_in_one_go(admin, owner, client):
    project = Project.objects.create(client=client, name="Web")
    track(project, None)
    services.create_grant(admin, owner, role(), client)

    def accounts(numbers: range) -> int:
        for n in numbers:
            account = account_of(admin, owner, f"a{n}")
            services.create_grant(admin, account, role(), client if n % 2 else project)
        api = api_as(admin)
        with CaptureQueriesContext(connection) as asked:
            assert api.get(ACCOUNTS).status_code == 200
        return len(asked)

    assert accounts(range(2)) == accounts(range(2, 20))


def test_the_list_finds_accounts_by_their_owner(admin, owner):
    owner.first_name, owner.last_name = "Omar", "Haddad"
    owner.save()
    track(owner, None)
    mine = account_of(admin, owner)
    account_of(admin, make_user("other"), "other")
    for term in ("walk-owner", "Omar", "Haddad", "Omar Haddad"):
        for field in ("", "&search_field=owner_name"):
            found = api_as(admin).get(f"{ACCOUNTS}?search={term}{field}").json()["results"]
            assert [row["id"] for row in found] == [mine.pk], (term, field)
    meta = api_as(admin).get("/api/v1/views/accounts.serviceaccount").json()
    assert {"key": "owner_name", "label": "Owner"} in meta["list"]["search_options"]


def test_an_account_whose_owner_is_inactive_says_so(admin, owner):
    account = account_of(admin, owner)
    token, _ = services.issue_api_token(admin, account)
    assert row_of(admin, account)["status"] == "Active"
    inactive(owner)
    assert row_of(admin, account)["status"] == INACTIVE_OWNER
    record = api_as(admin).get(f"{ACCOUNTS}{account.pk}").json()
    assert record["status"] == ApiToken.objects.get(pk=token.pk).status == INACTIVE_OWNER
    meta = api_as(admin).get("/api/v1/views/accounts.serviceaccount").json()
    assert INACTIVE_OWNER in str(meta)
    services.deactivate_service_account(admin, ServiceAccount.objects.get(pk=account.pk))
    assert row_of(admin, account)["status"] == "Inactive"


def test_a_grant_for_an_inactive_owner_says_to_reactivate_them(admin, owner, client):
    services.create_grant(admin, owner, role(), client)
    account = account_of(admin, owner)
    inactive(owner)
    line = {"user": account.pk, "role": "developer", "client": client.pk}
    refused = api_as(admin).post(GRANTS, line, format="json")
    assert refused.status_code == 400, refused.content
    assert "Reactivate the owner" in refused.content.decode()
