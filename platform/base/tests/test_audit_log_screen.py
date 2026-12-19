"""Settings > Audit log (M06-4, decision 0170 point 8): administrators read, nobody writes."""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from base.audit import services as audit
from base.audit.models import AuditEvent
from base.tests.authority_helpers import api_as, grant, make_user
from base.tests.authority_helpers import users as users  # noqa: F401
from base.tests.authority_helpers import world as world  # noqa: F401
from base.view_engine import xml_views

pytestmark = pytest.mark.django_db

LIST = "/api/v1/models/audit.auditevent/"


@pytest.fixture
def events(users) -> SimpleNamespace:  # noqa: F811
    admin = users["admin"]
    old = audit.record(
        admin, "grant.created", ("accounts.grant", "7"), detail={"role": "developer"}
    )
    AuditEvent.objects.filter(pk=old.pk).update(occurred_at=datetime(2026, 1, 5, tzinfo=UTC))
    other = audit.record(
        users["client_a"], "client.created", ("tenancy.client", "3"), outcome="denied"
    )
    system = audit.record(None, "api_token.revoked", ("accounts.apitoken", "9"))
    old.refresh_from_db()
    return SimpleNamespace(old=old, other=other, system=system)


def ids(response) -> set[int]:
    assert response.status_code == 200, response.content
    return {row["id"] for row in response.json()["results"]}


def domain(*leaves: list[Any]) -> dict[str, str]:
    return {"domain": json.dumps(list(leaves))}


# (d) the list, its filters and its search -----------------------------------------------------


def test_an_administrator_lists_events_with_who_what_and_when(users, events):  # noqa: F811
    rows = {r["id"]: r for r in api_as(users["admin"]).get(LIST).json()["results"]}
    assert {events.old.pk, events.other.pk, events.system.pk} <= set(rows)
    row = rows[events.old.pk]
    assert (row["actor_name"], row["action"], row["target_type"], row["target_id"]) == (
        "admin", "grant.created", "accounts.grant", "7",
    )  # fmt: skip
    assert row["outcome"] == "success" and row["occurred_at"].startswith("2026-01-05")
    assert rows[events.system.pk]["actor_name"] == "System"


def test_events_filter_by_actor_event_type_target_outcome_and_date_range(users, events):  # noqa: F811
    admin = api_as(users["admin"])
    assert ids(admin.get(LIST, domain(["actor_name", "=", "clienta"]))) == {events.other.pk}
    assert ids(admin.get(LIST, domain(["action", "=", "grant.created"]))) == {events.old.pk}
    assert ids(admin.get(LIST, domain(["target_type", "=", "tenancy.client"]))) == {events.other.pk}
    assert ids(admin.get(LIST, domain(["target_id", "=", "9"]))) == {events.system.pk}
    assert ids(admin.get(LIST, domain(["outcome", "=", "denied"]))) == {events.other.pk}
    assert ids(admin.get(LIST, {"filter": "denied"})) == {events.other.pk}
    cut = (datetime(2026, 1, 1, tzinfo=UTC) + timedelta(days=10)).isoformat()
    start = datetime(2026, 1, 1, tzinfo=UTC).isoformat()
    inside = domain(["occurred_at", ">=", start], ["occurred_at", "<", cut])
    assert ids(admin.get(LIST, inside)) == {events.old.pk}
    later = admin.get(LIST, domain(["occurred_at", ">=", cut]))
    assert events.old.pk not in ids(later) and events.other.pk in ids(later)


def test_events_search_by_action_and_target(users, events):  # noqa: F811
    admin = api_as(users["admin"])
    assert ids(admin.get(LIST, {"search": "token.revoked"})) == {events.system.pk}
    assert ids(admin.get(LIST, {"search": "tenancy.client"})) == {events.other.pk}


PLANTED = "hunter2-plain"  # a value the scrubber must hide (named so the secret scanner skips it)


def test_values_the_audit_scrubs_stay_scrubbed_on_the_screen(users):  # noqa: F811
    event = AuditEvent.objects.create(  # an old row, written before a key was on the allowlist
        action="old.event", detail={"api_key": PLANTED, "note": "kept"}
    )
    shown = api_as(users["admin"]).get(f"{LIST}{event.pk}")
    assert shown.status_code == 200
    text = shown.content.decode()
    assert PLANTED not in text and "kept" in text


# (d) administrators only, and read only ------------------------------------------------------


def test_a_non_administrator_gets_no_access_to_the_audit_log(users, events):  # noqa: F811
    developer = make_user("dev")
    grant(developer, "developer")
    for who in (developer, users["nobody"], users["client_a"]):
        client = api_as(who)
        assert client.get(LIST).status_code == 403
        assert client.get(f"{LIST}{events.old.pk}").status_code == 403
        assert client.get(LIST, {"search": "grant"}).status_code == 403


def test_no_write_route_exists_for_audit_events(users, events):  # noqa: F811
    admin = api_as(users["admin"])
    one = f"{LIST}{events.old.pk}"
    assert admin.post(LIST, {"action": "x"}, format="json").status_code == 405
    assert admin.patch(one, {"action": "x"}, format="json").status_code == 405
    assert admin.put(one, {"action": "x"}, format="json").status_code == 405
    assert admin.delete(one).status_code == 405
    events.old.refresh_from_db()
    assert events.old.action == "grant.created"


def test_the_screen_has_no_create_edit_or_delete_action():
    from base.audit.api import AUDIT_EVENT_API

    assert AUDIT_EVENT_API.read_only and not AUDIT_EVENT_API.actions


def test_the_menu_items_show_for_administrators_only(users):  # noqa: F811
    items = {i.key: i for g in xml_views.load().groups for i in g.items}
    developer = make_user("dev")
    grant(developer, "developer")

    def asking(user) -> Request:
        request = Request(APIRequestFactory().get("/"))
        request.user = user
        return request

    for key, label in (
        ("base.audit_auditevent_menu", "Audit log"),
        ("base.vault_secret_menu", "Secrets"),
    ):
        assert items[key].label == label
        assert items[key].allowed(asking(users["admin"])) is True
        assert items[key].allowed(asking(developer)) is False
        assert items[key].allowed(asking(users["nobody"])) is False
