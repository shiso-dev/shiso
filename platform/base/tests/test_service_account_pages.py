"""Service accounts are a list and a record like everything else (the engine's views), with the
tokens on the record. What the server must send and keep; `test_service_accounts` keeps the rules
of the accounts and tokens themselves."""

import json
from collections.abc import Iterator
from typing import Any

import pytest

from base.accounts.models import User
from base.audit.models import AuditEvent
from base.tracking import track

from .invitations_grants_helpers import api_as, make_admin, make_user
from .model_urls import TOKENS, tokens_of

pytestmark = pytest.mark.django_db

ACCOUNTS = "/api/v1/models/accounts.serviceaccount/"
VIEWS = "/api/v1/views/accounts.serviceaccount"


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


def walk(node: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield node
    for child in node.get("children", []):
        yield from walk(child)


def thread(account: int) -> str:
    return f"/api/v1/mail/threads/accounts.serviceaccount/{account}/messages/"


def test_the_record_and_its_row_say_name_owner_status_and_created(admin, owner):
    sa = create(admin, owner)
    for row in (
        api_as(admin).get(f"{ACCOUNTS}{sa['id']}").json(),
        api_as(admin).get(ACCOUNTS).json()["results"][0],
    ):
        assert (row["name"], row["owner"], row["status"]) == ("svc-ci", owner.pk, "Active")
        assert row["owner_name"] == "owner"
        assert row["date_joined"]
    url = f"{ACCOUNTS}{sa['id']}"
    assert api_as(admin).post(f"{url}/actions/deactivate", {}, format="json").status_code == 204
    assert api_as(admin).get(url).json()["status"] == "Inactive"


def test_the_views_are_a_list_and_a_form_with_tokens_messages_and_the_gear(admin):
    views = api_as(admin).get(VIEWS)
    assert views.status_code == 200, views.content
    meta = views.json()
    assert meta["create"]["allowed"] is True
    assert [c["field"] for c in meta["list"]["children"]] == [
        "username",
        "owner_name",
        "access",
        "status",
        "date_joined",
    ]
    nodes = list(walk(meta["form"]))
    assert {n["field"] for n in nodes if n.get("input")} == {"name", "owner"}
    tokens = [n for n in nodes if n.get("widget") == "api_tokens"]
    assert len(tokens) == 1
    assert [n["label"] for n in nodes if n["type"] == "tab"] == ["Tokens"]
    assert any(n["type"] == "chatter" for n in nodes)
    # New shows neither: there is no status and no day of creation before the save
    fields = {n["field"]: n for n in nodes if n.get("field")}
    assert fields["status"]["visible"] and fields["date_joined"]["visible"]
    buttons = {n["action"]: n for n in nodes if n["type"] == "button"}
    # Clear history stands on every record that has messages.
    assert set(buttons) == {"deactivate", "clear_history"}
    assert buttons["deactivate"]["confirm"].startswith("Its tokens stop working straight away.")
    assert buttons["deactivate"]["visible"]  # not offered once the account is inactive
    assert buttons["deactivate"]["final"] is True  # no Undo: nothing reactivates an account


def test_the_owner_field_offers_people_sorted_by_the_name_that_is_shown(admin, owner):
    last = make_user("zz-first")
    last.first_name = "Aaron"
    last.save()
    track(last, None)
    rows = api_as(admin).get("/api/v1/models/accounts.user/?ordering=name")
    assert rows.status_code == 200, rows.content
    shown = [row["display_name"] for row in rows.json()["results"]]
    assert shown[0] == "Aaron" and shown == sorted(shown, key=str.casefold)


def test_the_menu_opens_the_list_for_the_same_people(admin, owner):
    def navigation(user: User) -> str:
        return str(api_as(user).get("/api/v1/navigation?version=2").content)

    assert '"/service-accounts"' in navigation(admin)
    assert '"/service-accounts"' not in navigation(owner)
    assert api_as(owner).get(ACCOUNTS).status_code == 403
    assert api_as(owner).get(VIEWS).status_code == 404


def test_a_name_a_person_already_has_is_refused_not_broken(admin, owner):
    make_user("svc-ci")
    made = api_as(admin).post(ACCOUNTS, {"name": "ci", "owner": owner.pk}, format="json")
    assert made.status_code == 400, made.content


def test_a_token_is_nowhere_after_it_was_shown(admin, owner):
    sa = create(admin, owner)
    api = api_as(admin)
    raw = api.post(TOKENS, {"service_account": sa["id"]}, format="json").json()["token"]
    secret = raw.split("_", 2)[2]  # it can hold an underscore itself
    assert len(secret) > 40
    for path in (tokens_of(sa["id"]), ACCOUNTS, f"{ACCOUNTS}{sa['id']}", thread(sa["id"])):
        response = api.get(path)
        assert response.status_code == 200, (path, response.content)
        assert secret not in response.content.decode(), path
    assert secret not in json.dumps(list(AuditEvent.objects.values_list("detail", flat=True)))


def test_the_audit_log_opens_the_account(admin, owner):
    sa = create(admin, owner)
    api_as(admin).post(f"{ACCOUNTS}{sa['id']}/actions/deactivate", {}, format="json")
    events = api_as(admin).get("/api/v1/models/audit.auditevent/").json()["results"]
    for action in ("service_account.created", "service_account.deactivated"):
        event = next(e for e in events if e["action"] == action)
        assert event["target"][0].get("href") == f"/service-accounts/{sa['id']}", event["target"]


def test_the_messages_of_an_account_hold_its_changes_and_notes(admin, owner):
    sa = create(admin, owner)
    api = api_as(admin)
    api.post(f"{ACCOUNTS}{sa['id']}/actions/deactivate", {}, format="json")
    posted = api.post(thread(sa["id"]), {"body": "Retired.", "kind": "note"}, format="json")
    assert posted.status_code == 201, posted.content
    listed = api.get(thread(sa["id"])).json()["results"]
    assert any("Retired." in m["body"] for m in listed)
    changed = [c["label"].lower() for m in listed for c in m["changes"]]
    assert changed == ["active"]
    assert api_as(owner).get(thread(sa["id"])).status_code == 404
