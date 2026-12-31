"""Framework contracts: actions, scoped cards and private bounded interface state."""

import json
from dataclasses import replace
from unittest.mock import patch

import pytest

from base.accounts.models import Grant, NavigationEntry, Role, User
from base.tests.authority_helpers import api_as
from base.tests.authority_helpers import users as users
from base.tests.authority_helpers import world as world
from base.tests.mfa_helpers import add_totp
from base.view_engine.checks import validate
from base.view_engine.menu import Group, Item
from base.view_engine.registry import declarations

pytestmark = pytest.mark.django_db


def test_previous_navigation_contract_is_retained_for_a_minor_release(world, users):
    api = api_as(users["admin"])
    legacy = api.get("/api/v1/navigation")
    assert legacy["Deprecation"] == "true"
    assert set(legacy.json()) == {"hash", "apps"}
    items = [item for group in legacy.json()["apps"] for item in group["items"]]
    assert all(set(item) == {"key", "label", "route"} for item in items)
    assert any(item["route"] == "/" for item in items)
    assert all(item["route"] not in {"/attention", "/preferences"} for item in items)
    assert api.get("/api/v1/navigation?version=1").json() == legacy.json()
    assert api.get("/api/v1/navigation?version=3").status_code == 400


def test_attention_urgency_cursor_order_is_explicit_and_reversible(world, users):
    rows = [
        {
            "kind": kind,
            "id": str(priority),
            "label": kind,
            "raised_at": f"2026-01-0{4 - priority}T00:00:00Z",
            "route": "/projects/1",
            "key": f"2026-01-0{4 - priority}T00:00:00Z|{kind}|{priority}",
            "priority": priority,
            "clients": set(),
        }
        for priority, kind in enumerate(
            ["waiting_for_approval", "failed_operation", "stale_environment", "unassigned_database"]
        )
    ]
    api = api_as(users["admin"])
    with patch("shiso.attention.attention_items", return_value=rows):
        first = api.get("/api/v1/attention", {"ordering": "urgency", "page_size": "1"}).json()
        assert first["results"][0]["id"] == "0"
        second = api.get(first["next"]).json()
        assert second["results"][0]["id"] == "1"
        assert api.get(second["previous"]).json() == first
        assert api.get("/api/v1/attention").json()["results"][0]["id"] == "3"


def test_client_actions_are_trimmed_and_live_checked(world, users):
    denied = Item(
        "private", "Private action", "/actions/private", tag="private", model="agents.Host"
    )
    with patch(
        "base.view_engine.menu.declared_groups",
        return_value=iter([Group("more", "More", (denied,))]),
    ):
        assert api_as(users["client_a"]).get("/api/v1/navigation?version=2").json()["apps"] == []
    with patch(
        "base.view_engine.menu.declared_groups",
        return_value=iter([Group("more", "More", (denied,))]),
    ):
        assert api_as(users["client_a"]).get("/api/v1/client-actions/private").status_code == 404
    api = api_as(users["admin"])
    assert api.get("/api/v1/client-actions/attention").json()["tag"] == "attention"
    assert api.get("/api/v1/client-actions/not-registered").status_code == 404
    tree = api.get("/api/v1/navigation?version=2").json()
    assert tree["version"] == 2
    assert all("action" in item for app in tree["apps"] for item in app["items"])


def test_reused_client_action_tags_receive_the_selected_menu_parameters(world, users):
    first = Item(
        "first", "First", "/actions/first", tag="attention", parameters=(("mode", "first"),)
    )
    second = Item(
        "second", "Second", "/actions/second", tag="attention", parameters=(("mode", "second"),)
    )
    api = api_as(users["admin"])
    for route, expected in (("/actions/first", "first"), ("/actions/second", "second")):
        with patch(
            "base.view_engine.menu.declared_groups",
            return_value=iter([Group("more", "More", (first, second))]),
        ):
            response = api.get("/api/v1/client-actions/attention", {"route": route})
            assert response.json()["parameters"] == {"mode": expected}


def test_stale_pins_do_not_use_all_pin_slots(world, users):
    NavigationEntry.objects.bulk_create(
        [
            NavigationEntry(
                user=users["client_a"], kind="project", object_id=10000 + index, pinned=True
            )
            for index in range(20)
        ]
    )
    api = api_as(users["client_a"])
    response = api.post(
        "/api/v1/navigation-entries",
        {"kind": "project", "object_id": world.a1.pk, "pinned": True},
        format="json",
    )
    assert response.status_code == 200
    assert NavigationEntry.objects.filter(user=users["client_a"]).count() == 1


def test_pins_recents_ownership_scope_revocation_and_preferences(world, users):
    api = api_as(users["client_a"])
    api.default_format = "json"
    payload = {"kind": "project", "object_id": world.a1.pk, "pinned": True}
    row = api.post("/api/v1/navigation-entries", payload).json()
    assert row["pinned"] is True
    url = f"/api/v1/navigation-entries/{row['id']}"
    other = api_as(users["admin"])
    assert other.get(url).status_code == 404
    assert other.delete(url).status_code == 404
    assert other.get("/api/v1/navigation-entries").json()["results"] == []
    assert (
        api.post("/api/v1/navigation-entries", {**payload, "object_id": world.b1.pk}).status_code
        == 404
    )
    assert (
        api.patch(
            "/api/v1/interface-preferences",
            {
                "start_page": "project",
                "start_project": world.a1.pk,
                "action_views": {"/projects": "list"},
            },
            format="json",
        ).status_code
        == 200
    )
    assert other.get("/api/v1/interface-preferences").json()["start_page"] == "attention"
    api.post("/api/v1/navigation-entries", {**payload, "pinned": False})
    unpinned = api.get("/api/v1/interface-preferences").json()
    assert (unpinned["start_page"], unpinned["start_project"]) == ("attention", None)
    api.post("/api/v1/navigation-entries", payload)
    assert api.get("/api/v1/interface-preferences").json()["start_page"] == "project"
    Grant.objects.filter(user=users["client_a"]).delete()
    assert api.get(url).status_code == 404
    assert api.get("/api/v1/navigation-entries").json()["results"] == []
    assert api.get("/api/v1/interface-preferences").json()["start_page"] == "attention"


@pytest.mark.parametrize("body", [[], None, 1, "invalid"])
def test_preferences_reject_non_objects(world, users, body):
    assert (
        api_as(users["admin"])
        .generic(
            "PATCH",
            "/api/v1/interface-preferences",
            json.dumps(body),
            content_type="application/json",
        )
        .status_code
        == 400
    )


def test_navigation_entries_are_bounded_and_invalid_values_are_rejected(world, users):
    from base.tenancy.models import Project

    api = api_as(users["admin"])
    api.default_format = "json"
    for index in range(41):
        project = Project.objects.create(client=world.a, name=f"Recent {index}")
        assert (
            api.post(
                "/api/v1/navigation-entries", {"kind": "project", "object_id": project.pk}
            ).status_code
            == 200
        )
    assert NavigationEntry.objects.filter(user=users["admin"]).count() == 20
    for row in NavigationEntry.objects.filter(user=users["admin"]):
        assert (
            api.post(
                "/api/v1/navigation-entries",
                {"kind": "project", "object_id": row.object_id, "pinned": True},
            ).status_code
            == 200
        )
    assert (
        api.post(
            "/api/v1/navigation-entries",
            {"kind": "project", "object_id": world.a1.pk, "pinned": True},
        ).status_code
        == 400
    )
    assert (
        api.patch(
            "/api/v1/interface-preferences",
            {"start_page": "project", "start_project": world.a1.pk},
            format="json",
        ).status_code
        == 400
    )
    assert (
        api.post("/api/v1/navigation-entries", {"kind": "file", "object_id": 1}).status_code == 400
    )


def test_card_counts_follow_environment_scope_and_metadata_is_trimmed(world, users):
    api = api_as(users["env_a1_stg"])
    project = api.get(f"/api/v1/models/tenancy.project/{world.a1.pk}").json()
    assert project["environment_count"] == 1
    assert len(project["environment_statuses"]) == 1
    metadata = api.get("/api/v1/views/tenancy.Project").json()
    assert metadata["card"]["title"] == "name"
    assert metadata["workspace"]["model"] == "tenancy.Environment"
    declaration = declarations()["tenancy.Project"]
    assert declaration.card is not None and declaration.workspace is not None
    assert validate(
        replace(declaration, card=replace(declaration.card, count="missing")), declarations()
    )
    assert validate(
        replace(declaration, workspace=replace(declaration.workspace, parent_filter="missing")),
        declarations(),
    )


def test_settings_and_account_entries_are_separate_and_permission_trimmed(world, users, client):
    consultant = User.objects.create(username="u5b-settings-consultant")
    add_totp(consultant)  # every person has two-step sign-in
    Grant.objects.create(
        user=consultant, role=Role.objects.get(key="functional_consultant"), project=world.a1
    )
    admin_tree = api_as(users["admin"]).get("/api/v1/navigation?version=2").json()
    groups = {group["key"]: group for group in admin_tree["apps"]}
    assert [item["key"] for item in groups["account"]["items"]] == ["preferences"]
    assert [item["key"] for item in groups["base.menu_settings"]["items"]] == [
        "base.accounts_user_menu",
        "base.accounts_role_menu",
        "base.accounts_serviceaccount_menu",
        "base.accounts_menu_security",
        "backup.backup_menu_backups",
        "source.source_menu_code",
        "deploy.deploy_menu_deployments",
        "base.modules_module_menu",
        "base.mail_server_mailserver_menu",
        "monitoring.monitoring_alertrule_menu",
        "monitoring.monitoring_channel_menu",
        "monitoring.monitoring_alertrecipient_menu",
        "monitoring.monitoring_maintenancewindow_menu",
        "base.configuration_setting_menu",
        "base.vault_secret_menu",
        "base.audit_auditevent_menu",
    ]
    assert groups["base.menu_settings"]["items"][0]["route"] == "/access"
    assert "more" not in groups  # Resources are gone and Discovery is under Servers (0127)
    assert [item["key"] for item in groups["fleet.menu_servers"]["items"]] == [
        "fleet.agents_host_menu",
        "discovery.discovery_candidate_menu",
        "fleet.operations_operation_menu",
    ]
    consultant_tree = api_as(consultant).get("/api/v1/navigation?version=2").json()
    assert "base.menu_settings" not in {group["key"] for group in consultant_tree["apps"]}
    assert admin_tree["hash"] != consultant_tree["hash"]
    assert api_as(consultant).get("/api/v1/client-actions/preferences").status_code == 200
    client.force_login(users["admin"])
    response = client.get("/settings")
    assert (response.status_code, response["Location"]) == (302, "/access")
    assert client.get("/access").status_code == 200
    client.force_login(consultant)
    assert client.get("/settings").status_code == 404
    assert client.get("/access").status_code == 404


def test_navigation_hash_covers_removing_only_the_settings_tab(world, users):
    from base.view_engine.menu import Item

    allowed = Item.allowed

    api = api_as(users["admin"])
    before = api.get("/api/v1/navigation?version=2").json()

    SETTINGS_ITEMS = {
        "base.accounts_user_menu",
        "base.accounts_role_menu",
        "base.accounts_serviceaccount_menu",
        "base.accounts_menu_security",
        "base.modules_module_menu",
        "backup.backup_menu_backups",
        "source.source_menu_code",
        "deploy.deploy_menu_deployments",
        "base.mail_server_mailserver_menu",
        "monitoring.monitoring_alertrule_menu",
        "monitoring.monitoring_channel_menu",
        "monitoring.monitoring_alertrecipient_menu",
        "monitoring.monitoring_maintenancewindow_menu",
        "base.configuration_setting_menu",
        "base.vault_secret_menu",
        "base.audit_auditevent_menu",
    }

    def without_settings(item, request):
        return item.key not in SETTINGS_ITEMS and allowed(item, request)

    with patch.object(Item, "allowed", without_settings):
        after = api.get("/api/v1/navigation?version=2").json()
    assert before["hash"] != after["hash"]
    assert [group for group in before["apps"] if group["key"] != "base.menu_settings"] == after[
        "apps"
    ]


def test_account_header_role_names_are_server_data(world, users, client):
    import re

    client.force_login(users["admin"])
    response = client.get("/attention")
    match = re.search(
        r'<script id="start-data" type="application/json">(.*?)</script>',
        response.content.decode(),
    )
    assert match
    data = json.loads(match[1])
    assert data["user"]["display_name"] == users["admin"].username
    assert data["user"]["role_name"] == "Administrator"
