"""Visible and hidden items must agree with endpoint permissions in both directions."""

import json
import re
from typing import Any

import pytest
from django.test import RequestFactory

from base.accounts.models import Grant, Role, RoleCapability, User
from base.audit.models import AuditEvent
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.tests.model_urls import model_url
from base.view_engine.menu import declared_groups
from base.view_engine.shell import _api_request

pytestmark = pytest.mark.django_db

# Client-action items (no model, so `groups` decides) whose data is read from an administrator API.
MODEL_LESS_BEHIND_A_LIST = {
    "base.accounts_serviceaccount_menu",
    "base.accounts_menu_security",
    "backup.backup_menu_backups",
    "source.source_menu_code",
    "deploy.deploy_menu_deployments",
}


def asking(user: User) -> Any:
    """A request of this person, as the menu reads it: New is offered per person."""
    request = RequestFactory().get("/")
    request.user = user
    return _api_request(request)


def person(world: Any, role: str) -> User:
    if role == "administrator":
        return make_admin("nav-admin")
    user = make_user(f"nav-{role}")
    Grant.objects.create(
        user=user,
        role=Role.objects.get(key="functional_consultant" if role == "mixed" else role),
        client=world.a,
    )
    if role == "mixed":
        Grant.objects.create(user=user, role=Role.objects.get(key="developer"), project=world.a1)
    return user


@pytest.mark.parametrize("role", ["administrator", "developer", "functional_consultant", "mixed"])
def test_navigation_matches_every_list_in_both_directions(world, role):
    user = person(world, role)
    api = api_as(user)
    before = AuditEvent.objects.count()
    response = api.get("/api/v1/navigation?version=2")
    assert response.status_code == 200
    tree = response.json()
    assert AuditEvent.objects.count() == before
    assert tree == api.get("/api/v1/navigation?version=2").json()
    assert tree["version"] == 2
    assert len(tree["hash"]) == 64
    items = {item["key"]: item for group in tree["apps"] for item in group["items"]}
    assert "settings" not in items
    for group in declared_groups():
        for item in group.items:
            endpoint = {
                "base.accounts_user_menu": "grants",
                "base.accounts_menu_security": "session-limits",
                "backup.backup_menu_backups": "settings/backups",
                "source.source_menu_code": "settings/code",
                "deploy.deploy_menu_deployments": "settings/deployments",
                "base.accounts_role_menu": "role-settings",
                "base.accounts_serviceaccount_menu": "service-accounts",
                "base.tenancy_project_menu": "projects",
                "base.tenancy_client_menu": "clients",
                "fleet.operations_operation_menu": "operations",
                "base.modules_module_menu": "modules",
                "base.vault_secret_menu": "secrets",
                "base.audit_auditevent_menu": "audit-log",
                "base.configuration_setting_menu": "configuration",
                "fleet.agents_host_menu": "hosts",
                "discovery.discovery_candidate_menu": "discovery",
                "monitoring.monitoring_incident_menu": "incidents",
                "monitoring.monitoring_delivery_menu": "delivery-log",
                "monitoring.monitoring_alertrule_menu": "alert-rules",
                "monitoring.monitoring_channel_menu": "channels",
                "monitoring.monitoring_alertrecipient_menu": "alert-recipients",
                "monitoring.monitoring_maintenancewindow_menu": "maintenance-windows",
                "base.mail_server_mailserver_menu": "mail-servers",
                "mail.mail_notification_menu": "inbox",
            }.get(item.key, item.key)
            has_list = bool(item.model) or item.key in MODEL_LESS_BEHIND_A_LIST
            status = api.get(model_url(endpoint)).status_code if has_list else 200
            assert (item.key in items) == (status == 200), (role, item.key, status)
            if item.key in items:
                assert items[item.key]["action"] == item.action(asking(user))
                if item.tag:
                    action = api.get(f"/api/v1/client-actions/{item.tag}", {"route": item.route})
                    assert action.status_code == 200
                    assert action.json() == items[item.key]["action"]
    expected = {
        "attention",
        "mail.mail_notification_menu",
        "base.tenancy_project_menu",
        "base.tenancy_client_menu",
        "fleet.operations_operation_menu",
        "preferences",
        "monitoring.monitoring_incident_menu",
    }
    if role == "administrator":
        expected |= {
            "fleet.agents_host_menu",
            "discovery.discovery_candidate_menu",
            "base.accounts_user_menu",
            "base.accounts_role_menu",
            "base.accounts_serviceaccount_menu",
            "base.accounts_menu_security",
            "backup.backup_menu_backups",
            "source.source_menu_code",
            "deploy.deploy_menu_deployments",
            "base.modules_module_menu",
            "monitoring.monitoring_delivery_menu",
            "monitoring.monitoring_alertrule_menu",
            "monitoring.monitoring_channel_menu",
            "monitoring.monitoring_alertrecipient_menu",
            "monitoring.monitoring_maintenancewindow_menu",
            "base.mail_server_mailserver_menu",
            "base.vault_secret_menu",
            "base.audit_auditevent_menu",
            "base.configuration_setting_menu",
        }
    assert set(items) == expected
    assert [group["key"] for group in tree["apps"]] == [
        "attention",
        "mail.menu_inbox",
        "base.menu_projects",
        "fleet.menu_servers",
        "monitoring.menu_monitoring",
        *(["base.menu_settings"] if role == "administrator" else []),
        "account",
    ]
    if role == "administrator":  # Discovery is a second entry under Servers (decision 0127)
        servers = next(group for group in tree["apps"] if group["key"] == "fleet.menu_servers")
        under = [item["key"] for item in servers["items"]]
        assert under[:2] == ["fleet.agents_host_menu", "discovery.discovery_candidate_menu"]
    assert items["base.tenancy_project_menu"]["label"] == "Projects"
    assert items["attention"]["action"] == {"type": "client", "tag": "attention", "parameters": {}}
    assert items["base.tenancy_project_menu"]["action"]["type"] == "window"
    assert items["base.tenancy_project_menu"]["action"]["model"] == "tenancy.Project"
    assert items["base.tenancy_project_menu"]["action"]["views"] == [
        "card",
        "list",
        "workspace",
        "form",
    ]


def test_navigation_hash_changes_with_effective_permissions(world):
    api = api_as(person(world, "developer"))
    before = api.get("/api/v1/navigation?version=2").json()
    RoleCapability.objects.filter(role__key="developer", capability="discover_hosts").update(
        level="all"
    )
    after = api.get("/api/v1/navigation?version=2").json()
    assert before["hash"] != after["hash"]
    assert {"fleet.agents_host_menu", "discovery.discovery_candidate_menu"} <= {
        item["key"] for group in after["apps"] for item in group["items"]
    }


def test_shell_embeds_the_endpoint_tree(world, client):
    user = person(world, "functional_consultant")
    client.force_login(user)
    response = client.get("/environments")
    match = re.search(
        r'<script id="start-data" type="application/json">(.*?)</script>', response.content.decode()
    )
    assert match
    data = json.loads(match[1])
    assert data["navigation"] == client.get("/api/v1/navigation?version=2").json()
    assert "navigation_role" not in data["authority"]


def test_navigation_requires_authentication(client):
    assert client.get("/api/v1/navigation?version=2").status_code == 403
