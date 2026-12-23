"""SCANBTN: a server's scan is a button in the server form's header (primary while the server was
never scanned), and the workspace pane only says "Not scanned yet" instead of holding a button."""

from typing import Any

import pytest
from django.utils import timezone

from base.accounts.models import Grant, Role, RoleCapability
from base.audit.models import AuditEvent
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.tracking import track
from base.view_engine.registry import declarations
from fleet.operations.models import Operation
from fleet.tests.agents_helpers import make_host

pytestmark = pytest.mark.django_db


def scan_buttons(user: Any) -> list[dict[str, Any]]:
    """Every button the person is sent whose action is `scan`, wherever the form puts it."""
    response = api_as(user).get("/api/v1/views/agents.Host")
    assert response.status_code == 200
    found: list[dict[str, Any]] = []

    def walk(node: dict[str, Any]) -> None:
        if node.get("type") == "button" and node["action"] == "scan":
            found.append(node)
        for child in node.get("children", ()):
            walk(child)

    walk(response.json()["form"])
    return found


def test_the_header_offers_scan_primary_only_until_the_first_scan():
    buttons = {b["kind"]: b for b in scan_buttons(make_admin("scanbtn-admin"))}
    assert sorted(buttons) == ["primary", "secondary"]
    assert buttons["primary"]["visible"] == [
        "!",
        "|",
        ["scanned", "=", True],
        ["state", "!=", "enrolled"],
    ]
    assert buttons["secondary"]["visible"] == [
        "!",
        "|",
        ["scanned", "=", False],
        ["state", "!=", "enrolled"],
    ]
    assert {b["label"] for b in buttons.values()} == {"Scan this server"}


def test_the_workspace_declares_no_scan_button():
    workspace = declarations()["agents.Host"].workspace
    assert not {"scan_action", "scan_label"} & set(vars(workspace))


def person(key: str, capability: str) -> Any:
    role = Role.objects.create(key=key, name=key)
    RoleCapability.objects.create(role=role, capability=capability, level="all")
    user = make_user(key)
    Grant.objects.create(user=user, role=role)
    return user


def scan(user: Any, host: Any) -> Any:
    return api_as(user).post(
        f"/api/v1/models/agents.host/{host.pk}/actions/scan", {}, format="json"
    )


def test_a_person_with_the_scan_permission_starts_exactly_one_scan():
    host = make_host("scanbtn-ok", enrolled=True)
    assert scan(person("scanbtn-runner", "discover_hosts"), host).status_code == 200
    assert Operation.objects.filter(action_type="host.discover").count() == 1


def test_a_person_without_the_scan_permission_gets_403_and_a_denial_audit():
    host = make_host("scanbtn-denied", enrolled=True)
    assert scan(person("scanbtn-adder", "add_servers"), host).status_code == 403
    assert not Operation.objects.filter(action_type="host.discover").exists()
    assert AuditEvent.objects.filter(action="api.denied", outcome="denied").count() == 1


def test_a_revoked_server_is_not_scanned():
    host = make_host("scanbtn-revoked", enrolled=True)
    host.state, host.revoked_at = "revoked", timezone.now()
    host.save()
    track(host, None)
    assert scan(make_admin("scanbtn-admin2"), host).status_code in (403, 409)
    assert not Operation.objects.filter(action_type="host.discover").exists()
