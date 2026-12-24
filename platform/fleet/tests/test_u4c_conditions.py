"""Revision: typed browser conditions only narrow scoped rows, counts and exports."""

import csv
import io
import json
from unittest.mock import patch

import pytest
from django.http import StreamingHttpResponse

from base.accounts.list_permissions import may_read
from base.accounts.models import SavedFilter
from base.audit.models import AuditEvent
from base.tenancy.api import ClientViewSet, EnvironmentSerializer
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tests.permission_surface_helpers import principal
from fleet.operations import services
from fleet.operations.models import Operation

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("role", ["administrator", "developer", "functional_consultant"])
def test_custom_conditions_scope_groups_and_csv(world, role):
    api = api_as(
        make_admin("condition-admin") if role == "administrator" else principal(world, role)
    )
    domain = [["kind", "=", "staging"], ["project", "in", [world.a1.pk, world.b1.pk]]]
    params = {"domain": json.dumps(domain)}
    rows = api.get("/api/v1/models/tenancy.environment/", params).json()
    assert rows["count"] == (2 if role == "administrator" else 1)
    expected = {world.envs["A1-stg"].pk}
    if role == "administrator":
        expected.add(world.envs["B1-stg"].pk)
    assert {row["id"] for row in rows["results"]} == expected
    groups = api.get("/api/v1/models/tenancy.environment/", {**params, "group_by": "kind"}).json()
    assert groups["groups"] == [{"value": "staging", "label": "Staging", "count": len(expected)}]
    response = api.get("/api/v1/exports/tenancy.Environment", params)
    assert response.status_code == 200
    assert isinstance(response, StreamingHttpResponse)
    exported = list(
        csv.reader(io.StringIO(b"".join(response.streaming_content).decode("utf-8-sig")))
    )
    assert len(exported) == len(expected) + 1
    if role != "administrator":
        assert "B1-stg" not in str(exported)
    disjunction = ["|", ["name", "=", "B1-prod"], ["name", "=", "A1-prod"]]
    assert api.get(
        "/api/v1/models/tenancy.environment/", {"domain": json.dumps(disjunction)}
    ).json()["count"] == (2 if role == "administrator" else 1)


@pytest.mark.parametrize(
    "domain",
    [
        [["password", "=", "secret"]],
        [["project__client__name", "=", "B"]],
        [["kind", "ilike", "staging"]],
        [["kind", ">", "production"]],
        [["kind", "=", 1]],
        [["project", "=", True]],
        [["project", "in", [1, "2"]]],
        [["kind", "=", "unknown"]],
        [["name", "in", "text"]],
        ["|", ["kind", "=", "staging"]],
        {"kind": "staging"},
    ],
)
def test_invalid_custom_field_operator_value_or_tree_is_400(world, domain):
    response = api_as(principal(world, "developer")).get(
        "/api/v1/models/tenancy.environment/", {"domain": json.dumps(domain)}
    )
    assert response.status_code == 400
    assert "domain" in response.json()


@pytest.mark.parametrize("value", ["not-json", "[" * 3000 + "]" * 3000, "x" * 8001])
def test_bad_or_excessive_custom_json_is_400(world, value):
    response = api_as(principal(world, "developer")).get(
        "/api/v1/models/tenancy.environment/", {"domain": value}
    )
    assert response.status_code == 400 and "domain" in response.json()


@pytest.mark.parametrize(
    "domain, expected",
    [
        (["|", ["client", "=", 1], ["kind", "=", "staging"]], [["kind", "=", "staging"]]),
        (["!", ["client", "=", 1]], []),
        (
            ["&", ["client", "=", 1], "!", ["kind", "=", "production"]],
            ["!", ["kind", "=", "production"]],
        ),
    ],
)
def test_saved_custom_tree_drops_unreadable_fields_with_notice(
    world, domain, expected, monkeypatch
):
    admin = make_admin("saved-domain-admin")
    response = api_as(admin).post(
        "/api/v1/models/accounts.savedfilter/",
        {
            "model": "tenancy.Environment",
            "name": "Shared conditions",
            "shared": True,
            "presets": [],
            "domain": domain,
        },
        format="json",
    )
    assert response.status_code == 201, response.content
    saved = SavedFilter.objects.get(pk=response.json()["id"])
    assert saved.domain == domain
    # A reader who may not open the Clients list cannot use a condition on client (no role does
    # by default since decision 0134, so the list gate is closed for this test).
    real = may_read
    monkeypatch.setattr(
        "base.view_engine.conditions.may_read",
        lambda request, view: view is not ClientViewSet and real(request, view),
    )
    api = api_as(principal(world))
    state = api.get(f"/api/v1/models/accounts.savedfilter/{saved.pk}").json()
    assert state["domain"] == expected and state["notice"]
    assert saved.domain == domain  # Trimming a reader never edits the shared definition.
    rows = api.get(
        "/api/v1/models/tenancy.environment/", {"domain": json.dumps(state["domain"])}
    ).json()
    assert all(row["client"] == world.a.pk for row in rows["results"])
    options = api.get("/api/v1/views/tenancy.Environment").json()["list"]["filter_options"]
    assert "client" not in {item["key"] for item in options}
    assert (
        api.get("/api/v1/models/tenancy.environment/", {"domain": json.dumps(domain)}).status_code
        == 400
    )


@pytest.mark.parametrize("role", ["administrator", "developer", "functional_consultant"])
def test_operation_conditions_are_typed_and_keep_whole_operation_scope(world, role):
    admin = make_admin("condition-operation-admin")
    for key, targets in (("a", ["A1-stg"]), ("b", ["B1-stg"]), ("mixed", ["A1-stg", "B1-stg"])):
        services.create_operation(
            admin,
            action_type="noop.echo",
            action_version=1,
            targets=[{"type": "environment", "id": world.envs[target].pk} for target in targets],
            arguments={"message": "Typed conditions"},
            idempotency_key=key,
        )
    api = api_as(admin if role == "administrator" else principal(world, role))
    domain = [["action_version", ">=", 1], ["created_at", ">", "2000-01-01T00:00:00Z"]]
    assert api.get("/api/v1/models/operations.operation/", {"domain": json.dumps(domain)}).json()[
        "count"
    ] == (3 if role == "administrator" else 1)
    for bad in (True, "1", 1.1):
        response = api.get(
            "/api/v1/models/operations.operation/",
            {"domain": json.dumps([["action_version", "=", bad]])},
        )
        assert response.status_code == 400
    for date in ("yesterday", "2026-02-30T00:00:00Z", "2026-10-30", "2026-10-30T01:00:00"):
        assert (
            api.get(
                "/api/v1/models/operations.operation/",
                {"domain": json.dumps([["created_at", ">", date]])},
            ).status_code
            == 400
        )
    grouped = api.get("/api/v1/models/operations.operation/?group_by=action_type").json()
    assert grouped["groups"][0]["label"] == "Echo test"
    both = [
        ["environment", "=", world.envs["A1-stg"].pk],
        ["environment", "=", world.envs["B1-stg"].pk],
    ]
    result = api.get("/api/v1/models/operations.operation/", {"domain": json.dumps(both)})
    assert result.status_code == 200
    assert result.json()["count"] == (1 if role == "administrator" else 0)


def test_field_search_is_allowlisted_and_saved(world):
    api = api_as(make_admin("search-field-admin"))
    assert (
        api.get("/api/v1/models/tenancy.environment/?search=stg&search_field=name").json()["count"]
        == 3
    )
    assert (
        api.get("/api/v1/models/tenancy.environment/?search=staging&search_field=name").json()[
            "count"
        ]
        == 0
    )
    assert (
        api.get(
            "/api/v1/models/tenancy.environment/?search=secret&search_field=password"
        ).status_code
        == 400
    )
    saved = api.post(
        "/api/v1/models/accounts.savedfilter/",
        {
            "model": "tenancy.Environment",
            "name": "Type search",
            "presets": [],
            "search": "stg",
            "search_field": "name",
            "domain": [["name", "!=", "B1-stg"]],
        },
        format="json",
    )
    assert saved.status_code == 201
    assert saved.json()["search_field"] == "name"
    assert saved.json()["domain"] == [["name", "!=", "B1-stg"]]
    with patch.object(EnvironmentSerializer, "visible_fields", return_value={"id"}):
        assert (
            api.get(
                "/api/v1/models/tenancy.environment/?search=staging&search_field=kind"
            ).status_code
            == 400
        )
        assert (
            api.get("/api/v1/models/tenancy.environment/?search=prod").json()["count"] == 5
        )  # no visible field: nothing to search


def test_operation_presets_cover_all_display_words(world):
    metadata = (
        api_as(make_admin("eight-status-admin")).get("/api/v1/views/operations.Operation").json()
    )
    assert {item["label"] for item in metadata["filters"]["children"]} == {
        "Queued",
        "Running",
        "Cancelling",
        "Waiting for approval",
        "Rejected",
        "Needs attention",
        "Failed",
        "Cancelled",
        "Succeeded",
    }
    from fleet.operations.read_api import STATUS_WORDS

    assert set(STATUS_WORDS) == set(Operation.State.values)


def test_refused_shared_custom_write_audits_before_condition_validation(world):
    api = api_as(principal(world, "developer"))
    response = api.post(
        "/api/v1/models/accounts.savedfilter/",
        {
            "name": "Refused",
            "model": "tenancy.Environment",
            "shared": True,
            "presets": [],
            "domain": [["password", "=", "secret"]],
        },
        format="json",
    )
    assert response.status_code == 403
    assert not SavedFilter.objects.exists()
    assert AuditEvent.objects.filter(action="api.denied").count() == 1


def test_operation_delete_keeps_history_and_returns_the_same_plain_reason(world):
    admin = make_admin("history-admin")
    operation, _ = services.create_operation(
        admin,
        action_type="noop.echo",
        action_version=1,
        targets=[{"type": "environment", "id": world.envs["A1-stg"].pk}],
        arguments={"message": "History"},
        idempotency_key="history-delete",
    )
    api = api_as(admin)
    path = f"/api/v1/models/operations.operation/{operation.pk}"
    decision = api.get(path).json()["actions"]["delete"]
    refused = api.delete(path)
    assert decision["allowed"] is False
    assert refused.status_code == 405
    assert "DELETE" not in refused["Allow"]
    assert refused.json()["detail"] == decision["reason"]
    assert Operation.objects.filter(pk=operation.pk).exists()
