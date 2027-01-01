"""The UI contract is complete, deterministic and generated without database access."""

import json
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from django.core.management import call_command

from base.tests.model_urls import model_url

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[2]


def generate() -> str:
    output = StringIO()
    call_command(
        "spectacular", format="openapi-json", validate=True, fail_on_warn=True, stdout=output
    )
    return output.getvalue()


@pytest.fixture(scope="module")
def schema():
    generated = generate()
    assert generated.removesuffix("\n") == (ROOT / "docs/api/openapi.json").read_text()
    assert generate() == generated
    return json.loads(generated)


def body(operation: dict[str, Any], status: str = "200") -> dict[str, Any]:
    result: dict[str, Any] = operation["responses"][status]["content"]["application/json"]["schema"]
    return result


def test_scope_dependent_names_are_optional_read_only_fields(schema):
    components = schema["components"]["schemas"]
    for name, fields in {
        "Project": ["client_name"],
        "Environment": ["client_name", "project_name"],
        "Resource": ["host_name", "also_serves_outside_scope"],
        "Scan": ["host_name"],
    }.items():
        for field in fields:
            assert components[name]["properties"][field]["readOnly"] is True
            assert field not in components[name]["required"]
    target = components["OperationTargetRead"]
    assert "name" in target["properties"] and "name" not in target["required"]


def test_actions_are_read_only_with_allowed_or_reason_shapes(schema):
    for name in (
        "ClientDetail",
        "Project",
        "Environment",
        "Host",
        "Resource",
        "Proposal",
        "Operation",
        "Grant",
        "ServiceAccount",
        "ApiToken",
        "Scan",
        "Relation",
        "Role",
    ):
        action = schema["components"]["schemas"][name]["properties"]["actions"]
        assert action["readOnly"] is True
        allowed, denied = action["additionalProperties"]["oneOf"]
        assert allowed["properties"]["allowed"]["enum"] == [True]
        assert denied["properties"]["allowed"]["enum"] == [False]
        assert denied["required"] == ["allowed", "reason"]


def test_only_product_api_and_every_resolved_method_is_described(schema):
    from drf_spectacular.generators import EndpointEnumerator

    paths = schema["paths"]
    assert paths
    assert all(path.startswith("/api/v1/") for path in paths)
    expected = {
        (path.replace("{pk}", "{id}"), method.lower())
        for path, _, method, _ in EndpointEnumerator().get_api_endpoints()  # type: ignore[no-untyped-call]
        if path.startswith("/api/v1/")
    }
    assert {(path, method) for path, ops in paths.items() for method in ops} == expected
    assert all("responses" in op for ops in paths.values() for op in ops.values())


def test_every_collection_is_paginated_and_writes_describe_the_actual_body(schema):
    paths = schema["paths"]
    for path in (
        "roles",
        "grants",
        "hosts",
        "service-accounts",
        "resources",
        "operations",
        "clients",
        "projects",
        "environments",
        "scans",
        "relations",
        "proposals",
        "saved-filters",
        "models/accounts.apitoken/",
    ):
        ref = body(paths[model_url(path)]["get"])["$ref"].split("/")[-1]
        envelope = schema["components"]["schemas"][ref]
        if path in {"environments", "operations", "projects", "hosts"}:
            assert len(envelope["oneOf"]) == 2
            page_ref, group_ref = [item["$ref"].split("/")[-1] for item in envelope["oneOf"]]
            assert group_ref == "ListGroups"
            groups = schema["components"]["schemas"][group_ref]
            assert set(groups["required"]) == {"count", "groups", "has_more"}
            assert groups["properties"]["groups"]["type"] == "array"
            assert groups["properties"]["has_more"]["type"] == "boolean"
            item_ref = groups["properties"]["groups"]["items"]["$ref"].split("/")[-1]
            assert set(schema["components"]["schemas"][item_ref]["required"]) == {
                "value",
                "label",
                "count",
            }
            envelope = schema["components"]["schemas"][page_ref]
        assert set(envelope["required"]) == {"count", "next", "previous", "results"}
        assert envelope["properties"]["results"]["type"] == "array"
    create = paths["/api/v1/models/operations.operation/"]["post"]
    assert set(create["responses"]) == {"200", "202"}
    assert create["parameters"] == [
        {
            "in": "header",
            "name": "Idempotency-Key",
            "schema": {"type": "string"},
            "description": "1 to 200 characters; replay returns the existing operation.",
            "required": True,
        }
    ]
    fields = schema["components"]["schemas"]["OperationCreateRequest"]["properties"]
    given = {"action_type", "action_version", "targets", "arguments"}
    assert set(fields) == given | {"reason", "as_request"}
    for path in ("invitations", "grants", "hosts", "service-accounts"):
        assert "201" in paths[model_url(path)]["post"]["responses"]
    assert paths["/api/v1/models/accounts.grant/{id}"]["delete"]["responses"] == {
        "204": {"description": "No response body"}
    }


def test_list_preferences_saved_state_and_csv_have_their_actual_contracts(schema):
    paths = schema["paths"]
    saved = paths["/api/v1/models/accounts.savedfilter/"]["get"]
    model_parameter = next(
        parameter for parameter in saved["parameters"] if parameter["name"] == "model"
    )
    assert model_parameter["in"] == "query" and model_parameter["required"]
    fields = schema["components"]["schemas"]["SavedFilter"]["properties"]
    assert "owner" not in fields
    assert fields["can_edit"]["readOnly"] and fields["notice"]["readOnly"]
    for method in ("get", "patch", "delete"):
        ref = body(paths["/api/v1/view-preferences/{model}"][method])["$ref"].split("/")[-1]
        columns = schema["components"]["schemas"][ref]
        assert columns["required"] == ["columns"]
        assert columns["properties"]["columns"]["type"] == "array"
    export = paths["/api/v1/exports/{model}"]["get"]
    assert set(export["responses"]["200"]["content"]) == {"text/csv"}
    assert export["responses"]["200"]["content"]["text/csv"]["schema"] == {
        "type": "string",
        "format": "binary",
    }


def test_session_and_bearer_authentication_and_existing_filters(schema):
    schemes = schema["components"]["securitySchemes"]
    assert schemes["apiToken"]["scheme"] == "bearer"
    assert schemes["cookieAuth"] == {"type": "apiKey", "in": "cookie", "name": "sessionid"}
    resource = schema["paths"]["/api/v1/models/discovery.resource/"]["get"]
    assert resource["security"] == [{"apiToken": []}, {"cookieAuth": []}]
    assert {p["name"] for p in resource["parameters"]} == {
        "host",
        "environment",
        "kind",
        "state",
        "cursor",
        "page_size",
        "search",
        "ordering",
    }


def test_serializer_field_change_changes_the_generated_contract(schema, monkeypatch):
    from base.tenancy.api import ClientDetailSerializer

    monkeypatch.setattr(
        ClientDetailSerializer.Meta,
        "fields",
        [field for field in ClientDetailSerializer.Meta.fields if field != "slug"],
    )
    assert json.loads(generate()) != schema
