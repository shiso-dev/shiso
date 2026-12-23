"""U4a: startup validation, role trimming and metadata/data disclosure parity."""

from dataclasses import replace
from typing import Any
from unittest.mock import patch

import pytest
from django.core.checks import run_checks

from base.accounts import action_reasons as reasons
from base.accounts.api import IsAdministrator
from base.accounts.authority import AuthorityContext
from base.accounts.list_permissions import may_read
from base.accounts.models import Grant, Role, RoleCapability
from base.audit.models import AuditEvent
from base.tenancy.api import ClientViewSet, EnvironmentViewSet, ProjectViewSet
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as
from base.tests.permission_surface_helpers import principal
from base.tests.view_engine_helpers import request_for
from base.view_engine import access
from base.view_engine.checks import check_views, nodes, validate
from base.view_engine.declarations import Button, Field, Filter, Input, SmartButton, ViewWidget
from base.view_engine.registry import declarations
from base.view_engine.trimming import trimmed
from fleet.agents.api import HostViewSet
from fleet.operations.api import OperationViewSet
from fleet.operations.read_api import OperationDetailSerializer

from .agents_helpers import make_host
from .read_operations_helpers import read_operation as read_operation

pytestmark = pytest.mark.smoke


def field_names(node: Any) -> set[str]:
    if node is None:
        return set()
    return ({node["field"]} if "field" in node else set()) | {
        name for child in node.get("children", []) for name in field_names(child)
    }


def leaked_permission(value: Any) -> bool:
    """A node's `permission` attribute never reaches the wire (a field or label may say it)."""
    if isinstance(value, dict):
        return "permission" in value or any(leaked_permission(v) for v in value.values())
    return isinstance(value, list) and any(leaked_permission(v) for v in value)


def wire_nodes(node: Any) -> list[dict[str, Any]]:
    return (
        []
        if node is None
        else [node, *(child for item in node.get("children", []) for child in wire_nodes(item))]
    )


def test_declarations_validate_without_database():
    assert check_views() == []
    assert not [check for check in run_checks() if (check.id or "").startswith("view_engine.")]


@pytest.mark.parametrize(
    "mutation, message",
    [
        (Field(key="bad", field="password"), "Unknown field"),
        (Field(key="bad", field="name", widget="missing"), "Unknown field widget"),
        (Field(key="bad", field="name", ordering="password"), "Unsupported ordering"),
        (Field(key="bad", field="name", groups="new_capability"), "Unknown groups"),
        (Field(key="bad", field="name", visible=[["missing", "=", 1]]), "Unknown visibility"),
        (Button(key="bad", action="cancel"), "Unknown verb"),
        (Button(key="bad", action="edit", visible=[["missing", "=", 1]]), "Unknown visibility"),
        (Button(key="bad", action="edit", groups="administrator"), "object actions only"),
        (SmartButton(key="bad", action="missing"), "Unknown smart action"),
        (ViewWidget(key="bad", widget="missing"), "Unknown view widget"),
        (Field(key="name", field="name"), "duplicate key"),
        (Field(key="bad", field="name", help="no full stop"), "Help must be one plain sentence"),
        (Field(key="bad", field="name", help=" Padded. "), "Help must be one plain sentence"),
        (Field(key="bad", field="name", help="Long. " * 40), "Help must be one plain sentence"),
    ],
)
def test_validator_rejects_invalid_nodes(mutation, message):
    models = declarations()
    env = models["tenancy.Environment"]
    env = replace(env, form=replace(env.form, children=(*env.form.children, mutation)))
    assert any(message in error for error in validate(env, models))


def test_help_belongs_to_form_fields_and_reaches_the_form_metadata():
    models = declarations()
    host = models["agents.Host"]
    location = next(n for n in nodes(host.form) if n.key == "location" and isinstance(n, Input))
    assert location.help.startswith("Where the server is")
    assert validate(host, models) == []
    column = Field(key="where", field="location", help="Where it is.")
    invalid = replace(host, list=replace(host.list, children=(*host.list.children, column)))
    assert any("Help must be one plain sentence" in e for e in validate(invalid, models))


def test_validator_rejects_filter_search_and_action_outside_list_allowlists():
    models = declarations()
    env = models["tenancy.Environment"]
    invalid = replace(
        env,
        filters=replace(
            env.filters, children=(Filter(key="private", domain=[["password", "=", "guess"]]),)
        ),
    )
    with patch("base.view_engine.checks.declarations", return_value={env.model: invalid}):
        assert any("allowlist" in error.msg for error in check_views())
    invalid = replace(env, list=replace(env.list, search=("client__name",)))
    assert any("Search fields" in error for error in validate(invalid, models))
    project = models["tenancy.Project"]
    invalid = replace(project, actions=(replace(project.actions[0], parameters={"secret": "$id"}),))
    assert any("Unsupported action filters" in error for error in validate(invalid, models))


@pytest.mark.django_db
@pytest.mark.parametrize("role", ["administrator", "developer", "functional_consultant"])
def test_views_and_data_agree_in_both_directions(world, read_operation, role):
    admin, operation, _ = read_operation
    user = admin if role == "administrator" else principal(world, role)
    api = api_as(user)
    ids = {
        "tenancy.Client": world.a.pk,
        "tenancy.Project": world.a1.pk,
        "tenancy.Environment": world.envs["A1-stg"].pk,
        "operations.Operation": operation.pk,
        "agents.Host": make_host().pk,
    }
    for model, declaration in declarations().items():
        response = api.get(f"/api/v1/views/{model}")
        # Servers are installation-wide (decision 0049): client-scoped grants never open them.
        if model in {"agents.Host", "discovery.Candidate"} and role != "administrator":
            assert response.status_code == 404
            continue
        # An administrator-only list gives other roles 404 for its views and 403 for its data:
        # views and data refuse together.
        # Administrator-only: the old permission class, or access rows only administrators match.
        model_api = getattr(declaration.view, "api", None)
        rows_admin_only = bool(
            model_api
            and access.load().refusal(model_api.model, "read", AuthorityContext.for_user(user))
            == reasons.ADMINISTRATOR
        )
        admin_only = IsAdministrator in declaration.view.permission_classes or rows_admin_only
        if role != "administrator" and admin_only:
            assert response.status_code == 404
            assert api.get(declaration.endpoint).status_code == 403
            continue
        assert response.status_code == 200
        metadata = response.json()
        # A workspace child also carries `workspace_parent` (decision 0120), by role.
        assert set(metadata) - {"workspace_parent"} == {
            "hash",
            "list",
            "form",
            "filters",
            "actions",
            "create",
            "resource",
            "view_mode",
        } | ({"card"} if declaration.card else set()) | (
            {"workspace"} if declaration.model in {"tenancy.Project", "agents.Host"} else set()
        )
        assert metadata == api.get(f"/api/v1/views/{model}").json()
        assert not leaked_permission(metadata)
        if model not in ids:  # resources need a scan to exist; test_u5c2b reads them as each role
            continue
        for kind, cls, data in (
            (
                "list",
                declaration.list_serializer,
                api.get(declaration.endpoint).json()["results"][0],
            ),
            (
                "form",
                declaration.detail_serializer,
                api.get(f"{declaration.endpoint}{ids[model]}").json(),
            ),
        ):
            possible = cls(context={"request": request_for(user)}).visible_fields()
            original = {
                node.field for node in nodes(getattr(declaration, kind)) if isinstance(node, Field)
            }
            kept = field_names(metadata[kind])
            assert kept == original & possible, (role, model, kind, kept, possible)
            assert not (original - kept) & data.keys(), (role, model, kind)
            assert set(data) <= possible, (role, model, kind)
            buttons = [
                node for node in nodes(getattr(declaration, kind)) if isinstance(node, Button)
            ]
            for button in buttons:
                if button.action in {action.key for action in declaration.actions}:
                    continue
                if button.action == "clear_history":  # sent only to who may run it
                    assert (button.action in data["actions"]) == (role == "administrator")
                    continue
                assert button.action in data["actions"]


@pytest.mark.django_db
def test_mixed_log_scope_keeps_possible_nodes_but_object_checks_still_remove_fields(
    world, read_operation
):
    _, operation, _ = read_operation
    user = principal(world, "developer")
    RoleCapability.objects.filter(role__key="developer", capability="view_logs").update(
        level="none"
    )
    Grant.objects.create(
        user=user, role=Role.objects.get(key="operations"), environment=world.envs["A1-stg"]
    )
    operation.targets.append({"type": "environment", "id": world.envs["A1-prod"].pk})
    operation.save()
    api = api_as(user)
    form = api.get("/api/v1/views/operations.Operation").json()["form"]
    assert {"result", "steps", "latest_plan"} <= field_names(form)
    data = api.get(f"/api/v1/models/operations.operation/{operation.pk}").json()
    assert not {"result", "steps", "latest_plan"} & data.keys()
    assert {"result", "steps", "latest_plan"} <= OperationDetailSerializer(
        context={"request": request_for(user)}
    ).visible_fields()


@pytest.mark.django_db
def test_list_gates_and_metadata_never_audit_denials(world):
    user = principal(world)
    before = AuditEvent.objects.count()
    request = request_for(user)
    assert not may_read(request, HostViewSet)
    assert may_read(request, EnvironmentViewSet)
    assert may_read(request, OperationViewSet)
    api = api_as(user)
    assert api.get("/api/v1/search?q=ab").status_code == 200
    assert api.get("/api/v1/attention").status_code == 200
    assert api.get("/api/v1/navigation").status_code == 200
    assert AuditEvent.objects.count() == before


@pytest.mark.django_db
@pytest.mark.parametrize("role", ["administrator", "developer", "functional_consultant"])
def test_permission_probes_and_view_loads_have_no_audit_side_effects(world, read_operation, role):
    admin, _, _ = read_operation
    user = admin if role == "administrator" else principal(world, role)
    before = AuditEvent.objects.count()
    api = api_as(user)
    for model, declaration in declarations().items():
        response = api.get(f"/api/v1/views/{model}")
        assert response.status_code in (200, 404)
        if response.status_code == 200:
            assert api.get(declaration.endpoint).status_code == 200
    for cls in (ClientViewSet, ProjectViewSet, EnvironmentViewSet, OperationViewSet):
        request = request_for(user)
        view = cls(request=request, kwargs={}, action="list", detail=False)
        may_read(request, cls)
        request._request.method = "POST"
        view.action = "create"
        permissions: list[Any] = list(view.get_permissions())
        assert all(p.allows(request, view) for p in permissions) == (
            role == "administrator" or cls is OperationViewSet
        )
    assert AuditEvent.objects.count() == before


@pytest.mark.django_db
@pytest.mark.parametrize("method", ["post", "patch", "delete"])
def test_real_inventory_write_refusal_still_audits(world, method):
    api = api_as(principal(world, "developer"))
    endpoint = "/api/v1/models/tenancy.environment/"
    if method != "post":
        endpoint += f"{world.envs['A1-stg'].pk}"
    before = AuditEvent.objects.filter(action="api.denied").count()
    assert getattr(api, method)(endpoint, {"name": "Refused"}, format="json").status_code == 403
    assert AuditEvent.objects.filter(action="api.denied").count() == before + 1


@pytest.mark.django_db
def test_unknown_and_forbidden_views_are_identical_404(world):
    user = principal(world)
    api = api_as(user)
    env = declarations()["tenancy.Environment"]
    # An installed app may declare a model whose list this person may not open.
    forbidden = replace(env, model="agents.Host", view=HostViewSet)
    with patch("base.view_engine.api.declarations", return_value={forbidden.model: forbidden}):
        hidden = api.get("/api/v1/views/agents.Host")
        missing = api.get("/api/v1/views/missing.Model")
    assert (hidden.status_code, hidden.content) == (missing.status_code, missing.content)
    assert hidden.status_code == 404
    assert api.__class__().get("/api/v1/views/tenancy.Environment").status_code == 403


@pytest.mark.django_db
def test_smart_button_list_gate_and_hash_follow_live_permissions(world):
    user = principal(world, "developer")
    request = request_for(user)
    project = declarations()["tenancy.Project"]
    first = trimmed(project, request)
    assert first["actions"][0]["parameters"] == {"project": "$id"}
    with patch("base.view_engine.trimming.may_read", return_value=False):
        second = trimmed(project, request)
    assert second["actions"] == [] and first["hash"] != second["hash"]
    assert "smartbutton" not in str(second["form"])
    before = api_as(user).get("/api/v1/views/operations.Operation").json()
    RoleCapability.objects.filter(role__key="developer", capability="view_logs").update(
        level="none"
    )
    after = api_as(user).get("/api/v1/views/operations.Operation").json()
    assert before["hash"] != after["hash"]


@pytest.mark.django_db
def test_declared_and_validated_browser_filters_execute_only_on_scoped_lists(world):
    api = api_as(principal(world, "developer"))
    response = api.get("/api/v1/models/tenancy.environment/?filter=production").json()
    assert response["count"] == 1
    assert response["results"][0]["id"] == world.envs["A1-prod"].pk
    assert api.get("/api/v1/models/tenancy.environment/?filter=missing").status_code == 400
    assert (
        api.get("/api/v1/models/tenancy.environment/", {"domain": '[["client","=",999]]'}).json()[
            "count"
        ]
        == 0
    )
    assert (
        api.get(
            "/api/v1/models/tenancy.environment/", {"domain": '[["password","=","guess"]]'}
        ).status_code
        == 400
    )
