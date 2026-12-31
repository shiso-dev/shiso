"""Filters of one group mean "or", as in Odoo (packet statusor)."""

import csv
import io
from itertools import combinations
from typing import Any
from urllib.parse import urlencode

import pytest
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from base.accounts.models import User
from base.tenancy.models import Client, Environment, Project
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.view_engine.filters import field_of
from base.view_engine.registry import declarations
from base.view_engine.trimming import trimmed
from discovery.tests.discovery_access_helpers import seed_resource
from fleet.tests.agents_helpers import make_host, make_operation
from monitoring.tests.alerts_helpers import make_incident

pytestmark = pytest.mark.django_db

# The groups of every search view that has filters, in menu order.
GROUPS = {
    "accounts.ServiceAccount": [["inactive"]],
    "accounts.User": [["invited", "inactive"], ["archived"], ["two_step_missing"]],
    "audit.AuditEvent": [["denied", "failed"]],
    "mail_server.MailServer": [["none", "starttls", "ssl"], ["archived"]],
    "modules.Module": [["installed", "available", "to_install", "to_uninstall", "failed"]],
    "tenancy.Client": [["inactive"]],
    "tenancy.Environment": [
        ["production", "staging", "development"],
        ["not_checked"],
        ["open_incidents"],
    ],
    "tenancy.Project": [["open_incidents"], ["environment_problems"]],
    "discovery.Candidate": [["runtime", "postgres_server", "database", "filestore", "route"]],
    "discovery.Resource": [
        ["runtime", "postgres_server", "database", "filestore", "route"],
        ["candidate", "adopted", "rejected", "gone"],
    ],
    "agents.Host": [["pending", "enrolled", "revoked"]],
    "operations.Operation": [
        [
            "queued",
            "running",
            "canceling",
            "waiting_for_approval",
            "rejected",
            "needs_attention",
            "failed",
            "canceled",
            "succeeded",
        ]
    ],
    "mail.Notification": [["unread", "read"]],
    "monitoring.AlertRule": [["critical", "warning", "info"]],
    "monitoring.Channel": [["archived"]],
    "monitoring.Delivery": [
        ["queued", "sent", "failed", "skipped"],
        ["opened", "reminder", "recovered"],
    ],
    "monitoring.Incident": [["open", "acknowledged", "recovered"], ["critical", "warning"]],
    "source.Branch": [["present", "deleted"]],
    "source.Commit": [["problems", "waiting"], ["on_branch", "off_branch"]],
    "source.Repository": [["main", "submodule"], ["works", "not_verified", "needs_attention"]],
}


def declared() -> dict[str, list[list[str]]]:
    found: dict[str, list[list[str]]] = {}
    for model, views in sorted(declarations().items()):
        if views.filters.children and not model.startswith("sample_extension"):
            groups: dict[int, list[str]] = {}
            for node in views.filters.children:
                groups.setdefault(node.group, []).append(node.key)
            found[model] = list(groups.values())
    return found


def ids(api: Any, model: str, **query: str) -> set[Any]:
    response = api.get(f"/api/v1/models/{model.lower()}/?{urlencode(query)}")
    assert response.status_code == 200, (model, query, response.content)
    return {row["id"] for row in response.json()["results"]}


@pytest.fixture
def seeded(db) -> User:
    admin = make_admin("statusor-admin")
    client = Client.objects.create(name="Al Noor", slug="al-noor")
    Client.objects.create(name="Old", slug="old", is_active=False)
    project = Project.objects.create(name="Books", client=client)
    for kind in ("production", "staging", "development"):
        env = Environment.objects.create(project=project, client=client, name=kind, kind=kind)
    make_incident(environment=env, state="acknowledged")
    make_incident(host=make_host("web-1", enrolled=True))
    seed_resource(make_host("web-2"), "odoo", env)
    seed_resource(make_host("web-3"), "other")
    for state in ("waiting_for_approval", "succeeded", "failed", "queued"):
        operation = make_operation()
        operation.state = state
        operation.save()
    User.objects.filter(pk=make_user("statusor-off").pk).update(is_active=False)
    return admin


def test_every_search_view_is_grouped() -> None:
    """Rule 2."""
    assert declared() == GROUPS


def test_a_group_never_gives_fewer_rows_than_one_of_its_filters(seeded) -> None:
    api = api_as(seeded)
    told = 0
    for model, groups in declared().items():
        for group in groups:
            for first, second in combinations(group, 2):
                one, two = ids(api, model, filter=first), ids(api, model, filter=second)
                both = ids(api, model, filter=f"{first},{second}")
                assert both >= one | two, (model, first, second)
                told += bool(one and two)
    assert told >= 8  # or the seed says nothing


def test_one_group_is_or_and_two_groups_are_and(seeded) -> None:
    """Rule 1, and the list, its groups and its export give the same rows."""
    api = api_as(seeded)
    model = "operations.operation"
    waiting = ids(api, model, filter="waiting_for_approval")
    done = ids(api, model, filter="succeeded")
    assert waiting and done
    query = "waiting_for_approval,succeeded"
    assert ids(api, model, filter=query) == waiting | done
    grouped = api.get(f"/api/v1/models/{model}/", {"filter": query, "group_by": "status"}).json()
    assert sum(group["count"] for group in grouped["groups"]) == len(waiting | done)
    response: Any = api.get("/api/v1/exports/operations.Operation", {"filter": query})
    content = b"".join(response.streaming_content).decode("utf-8-sig")
    assert len(list(csv.reader(io.StringIO(content)))) == len(waiting | done) + 1

    incidents = "monitoring.incident"
    acknowledged = ids(api, incidents, filter="acknowledged")
    critical = ids(api, incidents, filter="critical")
    assert ids(api, incidents, filter="acknowledged,critical") == acknowledged & critical


def test_what_is_added_to_a_favourite_in_its_group_only_narrows_it(seeded) -> None:
    """Rule 3: a key with a number (`succeeded~1`) is a group of its own, as for words."""
    assert field_of("succeeded~1") == "succeeded"
    api = api_as(seeded)
    model = "operations.operation"
    assert ids(api, model, filter="waiting_for_approval,succeeded~1") == set()
    assert ids(api, model, filter="succeeded,succeeded~1") == ids(api, model, filter="succeeded")
    Client.objects.filter(slug="old").update(is_active=False)
    assert ids(api, "tenancy.client", filter="inactive~1") == ids(
        api, "tenancy.client", filter="inactive"
    )
    saved = save(api, "Waiting", presets=["waiting_for_approval", "succeeded~1"])
    assert saved.status_code == 201, saved.content
    assert saved.json()["presets"] == ["waiting_for_approval", "succeeded~1"]
    assert not saved.json()["notice"]


def save(api: Any, name: str, *, key: str = "", **more: Any) -> Any:
    body = {"name": name, "model": "operations.Operation", "presets": [], "search": "",
            "ordering": "", "group_by": "", **more}  # fmt: skip
    return api.post(
        "/api/v1/models/accounts.savedfilter/",
        body,
        format="json",
        HTTP_IDEMPOTENCY_KEY=key or f"{name}-{body['presets']}-{body.get('shared')}",
    )


def test_two_favourites_of_one_list_cannot_have_one_name() -> None:
    """Rule 4, as Odoo: per person for one's own, among all for the shared ones; any case."""
    mine, theirs = api_as(make_admin("names-a")), api_as(make_admin("names-b"))
    first = save(mine, "Mine")
    assert first.status_code == 201, first.content
    again = save(mine, " mine ", key="again")
    assert again.status_code == 400 and "already" in again.json()["name"][0], again.content
    assert save(theirs, "Mine", key="theirs").status_code == 201
    assert save(mine, "Mine", shared=True).status_code == 201
    refused = save(theirs, "MINE", shared=True)
    assert refused.status_code == 400 and "shared" in refused.json()["name"][0], refused.content
    other = save(mine, "Other").json()["id"]
    url = "/api/v1/models/accounts.savedfilter/"
    assert mine.patch(f"{url}{other}", {"name": "Mine"}, format="json").status_code == 400
    assert mine.patch(f"{url}{other}", {"name": "OTHER"}, format="json").status_code == 200


def test_a_stored_double_can_still_be_changed() -> None:
    """Rule 4: stored doubles stay as they are."""
    admin = make_admin("names-stored")
    api = api_as(admin)
    one = save(api, "Twice").json()["id"]
    from base.accounts.models import SavedFilter

    SavedFilter.objects.create(owner=admin, name="Twice", model="operations.Operation")
    url = f"/api/v1/models/accounts.savedfilter/{one}"
    assert api.patch(url, {"ordering": "id"}, format="json").status_code == 200
    assert api.patch(url, {"name": "Twice"}, format="json").status_code == 200


def test_no_two_fields_of_a_custom_filter_have_one_word() -> None:
    """Rule 5."""
    request = Request(APIRequestFactory().get("/"))
    request.user = make_admin("labels")
    twice = []
    for model, views in sorted(declarations().items()):
        if views.list is None:
            continue
        labels = [o["label"] for o in trimmed(views, request)["list"].get("filter_options", [])]
        twice += [(model, label) for label in set(labels) if labels.count(label) > 1]
    assert not twice
