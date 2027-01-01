"""Saved state cannot grant scope or expose another person's preferences."""

from dataclasses import replace
from typing import Any
from unittest.mock import patch

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from base.accounts.models import ColumnPreference, SavedFilter
from base.audit.models import AuditEvent
from base.view_engine.declarations import Filter
from base.view_engine.registry import declarations

from .authority_helpers import world as world
from .invitations_grants_helpers import api_as, make_admin
from .permission_surface_helpers import principal

pytestmark = pytest.mark.django_db
URL = "/api/v1/models/accounts.savedfilter/"
MODEL = "tenancy.Environment"


def state(model: str = MODEL, **changes: Any) -> dict[str, Any]:
    return {
        "name": "Staging work",
        "model": model,
        "shared": False,
        "presets": ["staging" if model == MODEL else "running"],
        "search": "",
        "ordering": "",
        "group_by": "",
        **changes,
    }


@pytest.mark.parametrize("model", [MODEL, "operations.Operation"])
@pytest.mark.parametrize("role", ["administrator", "developer", "functional_consultant"])
def test_own_saved_filter_lifecycle_and_private_404(world, model, role):
    admin = make_admin("saved-admin")
    user = admin if role == "administrator" else principal(world, role)
    api = api_as(user)
    response = api.post(URL, state(model), format="json")
    assert response.status_code == 201, response.content
    data = response.json()
    assert data["can_edit"] and not data["shared"]
    endpoint = f"{URL}{data['id']}"
    listing = api.get(URL, {"model": model}).json()
    assert listing["count"] == 1 and listing["results"][0] == data
    assert set(listing) == {"count", "next", "previous", "results"}
    assert api.patch(endpoint, {"name": "Renamed"}, format="json").status_code == 200
    other = api_as(principal(world, "operations"))
    for method in ("get", "patch", "delete"):
        assert getattr(other, method)(endpoint, {}, format="json").status_code == 404
    assert other.get(URL, {"model": model}).json()["count"] == 0
    assert api.delete(endpoint).status_code == 204
    assert api.get(endpoint).status_code == 404


@pytest.mark.parametrize("role", ["developer", "functional_consultant"])
def test_only_administrator_can_write_shared_filters_and_refusals_audit(world, role):
    admin_user = make_admin("shared-admin")
    admin = api_as(admin_user)
    user = api_as(principal(world, role))
    before = AuditEvent.objects.filter(action="api.denied").count()
    assert user.post(URL, state(shared=True), format="json").status_code == 403
    assert not SavedFilter.objects.exists()
    assert AuditEvent.objects.filter(action="api.denied").count() == before + 1
    data = admin.post(URL, state(shared=True), format="json").json()
    endpoint = f"{URL}{data['id']}"
    assert user.get(endpoint).status_code == 200
    assert not user.get(endpoint).json()["can_edit"]
    assert user.patch(endpoint, {"name": "Refused"}, format="json").status_code == 403
    assert user.delete(endpoint).status_code == 403
    assert AuditEvent.objects.filter(action="api.denied").count() == before + 3
    assert admin.patch(endpoint, {"name": "Changed"}, format="json").status_code == 200
    assert admin.delete(endpoint).status_code == 204
    for verb in ("created", "changed", "deleted"):
        event = AuditEvent.objects.get(action=f"saved_filter.{verb}")
        assert event.actor_id == admin_user.pk
        assert event.detail["model"] == MODEL
        assert event.detail["name"] in {"Staging work", "Changed"}


@pytest.mark.parametrize("role", ["administrator", "developer", "functional_consultant"])
def test_shared_filter_trimmed_choices_drop_with_notice_and_never_widen_scope(world, role):
    models = declarations()
    env = models[MODEL]
    models = {
        **models,
        MODEL: replace(
            env,
            filters=replace(
                env.filters,
                children=(
                    *env.filters.children,
                    Filter(
                        key="private_b",
                        label="Private B",
                        groups="administrator",
                        domain=[["client", "=", world.b.pk]],
                        group=9,  # another question than the kind: it still narrows
                    ),
                ),
            ),
        ),
    }
    admin = make_admin("trim-admin")
    api = api_as(admin if role == "administrator" else principal(world, role))
    with (
        patch("base.view_engine.saved_filters.declarations", return_value=models),
        patch("base.view_engine.trimming.declarations", return_value=models),
        patch("base.view_engine.filters.declarations", return_value=models),
    ):
        saved = api_as(admin).post(
            URL,
            state(shared=True, presets=["staging", "private_b"], group_by="client"),
            format="json",
        )
        assert saved.status_code == 201, saved.content
        data = api.get(f"{URL}{saved.json()['id']}").json()
        assert data["presets"] == (
            ["staging", "private_b"] if role == "administrator" else ["staging"]
        )
        assert bool(data["notice"]) == (role != "administrator")
        assert data["group_by"] == "client"
        rows = api.get(
            "/api/v1/models/tenancy.environment/", {"filter": ",".join(data["presets"])}
        ).json()
        assert rows["count"] == (1 if role == "administrator" else 2)
        assert all(
            row["client"] == (world.b.pk if role == "administrator" else world.a.pk)
            for row in rows["results"]
        )


@pytest.mark.parametrize(
    "change",
    [
        {"domain": [["password", "=", "secret"]]},
        {"presets": ["unknown"]},
        {"group_by": "password"},
        {"ordering": "password"},
        {"ordering": "name,,"},
    ],
)
def test_saved_filter_accepts_only_declared_url_choices(world, change):
    response = api_as(make_admin("invalid-saved-admin")).post(URL, state(**change), format="json")
    assert response.status_code == 400
    assert not SavedFilter.objects.exists()


def test_saved_filter_model_gate_and_immutable_sharing(world):
    api = api_as(principal(world))
    for model in ("agents.Host", "missing.Model"):
        assert api.get(URL, {"model": model}).status_code == 404
        assert api.post(URL, state(model), format="json").status_code == 404
    assert api.get(URL).status_code == 404
    data = api.post(URL, state(), format="json").json()
    for changes in ({"shared": True}, {"model": "operations.Operation"}):
        assert api.patch(f"{URL}{data['id']}", changes, format="json").status_code == 400


@pytest.mark.parametrize("model", [MODEL, "operations.Operation"])
@pytest.mark.parametrize("role", ["administrator", "developer", "functional_consultant"])
def test_column_preferences_are_ordered_personal_trimmed_and_reset(world, model, role):
    user = make_admin("columns-admin") if role == "administrator" else principal(world, role)
    api = api_as(user)
    endpoint = f"/api/v1/view-preferences/{model}"
    view = api.get(f"/api/v1/views/{model}").json()["list"]
    declared_columns = [node["key"] for node in view["children"]]
    # a column that is off until it is chosen is no default
    defaults = [node["key"] for node in view["children"] if not node.get("optional")]
    assert set(defaults) <= set(declared_columns)
    assert api.get(endpoint).json() == {"columns": defaults}
    chosen = [defaults[-1], defaults[0]]
    declared = [defaults[0], defaults[-1]]
    assert api.patch(
        endpoint, {"columns": [*chosen, "unknown", "password", chosen[0]]}, format="json"
    ).json() == {"columns": declared}
    assert api.get(endpoint).json()["columns"] == declared
    other = api_as(principal(world, "operations"))
    assert other.get(endpoint).json()["columns"] != chosen
    ColumnPreference.objects.filter(user=user).update(
        columns=["password", "client", "requester", defaults[0]]
    )
    kept = api.get(endpoint).json()["columns"]
    assert set(kept) <= set(defaults)
    assert "password" not in kept
    assert api.delete(endpoint).json()["columns"] == defaults
    assert not ColumnPreference.objects.filter(user=user).exists()
    assert api.patch(endpoint, {"columns": []}, format="json").json()["columns"] == defaults


def test_saved_filter_page_does_not_add_queries_per_shared_row(world):
    admin = make_admin("saved-query-admin")
    api = api_as(principal(world, "developer"))
    SavedFilter.objects.create(owner=admin, **state(shared=True))
    with CaptureQueriesContext(connection) as one:
        assert api.get(URL, {"model": MODEL}).json()["count"] == 1
    SavedFilter.objects.bulk_create(
        [
            SavedFilter(owner=admin, **state(shared=True, name=f"Shared {index}"))
            for index in range(9)
        ]
    )
    with CaptureQueriesContext(connection) as many:
        assert api.get(URL, {"model": MODEL}).json()["count"] == 10
    assert len(one) == len(many)


def test_forbidden_column_view_is_404(world):
    api = api_as(principal(world))
    for method in ("get", "patch", "delete"):
        assert (
            getattr(api, method)(
                "/api/v1/view-preferences/agents.Host", {"columns": []}, format="json"
            ).status_code
            == 404
        )
