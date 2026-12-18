"""A3: the administrator API for hosts and enrolment tokens (/api/v1/models/agents.host/...)."""

import json
from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from base.audit.models import AuditEvent
from base.tests.agents_helpers import error_of
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from fleet.agents.models import Agent, EnrollmentToken, Host

from .agents_helpers import make_agent

pytestmark = pytest.mark.django_db


def create_host(api: Any, name: str = "db-1") -> Any:
    response = api.post("/api/v1/models/agents.host/", {"name": name}, format="json")
    assert response.status_code == 201, response.content
    return response.json()


def test_create_list_and_read_a_host():
    api = api_as(make_admin())
    host = create_host(api)
    assert host["state"] == "pending" and host["agent"] is None and host["machine_id"] == ""
    assert api.get("/api/v1/models/agents.host/").json()["results"][0]["id"] == host["id"]
    assert api.get(f"/api/v1/models/agents.host/{host['id']}").json()["name"] == "db-1"
    assert api.get("/api/v1/models/agents.host/999999999").status_code == 404
    assert api.post("/api/v1/models/agents.host/", {"name": ""}, format="json").status_code == 400
    event = AuditEvent.objects.get(action="host.created")
    assert event.detail == {"name": "db-1"} and event.target_id == str(host["id"])


def test_an_enrolment_token_is_shown_once_uncached_and_stored_only_as_a_hash():
    admin = make_admin()
    api = api_as(admin)
    host = create_host(api)
    response = api.post(
        f"/api/v1/models/agents.host/{host['id']}/actions/enrollment-tokens", {}, format="json"
    )
    assert response.status_code == 201 and response["Cache-Control"] == "no-store"
    body = response.json()
    raw = body["token"]
    assert len(raw) == 43 and body["platform_url"] and body["host"] == host["id"]
    stored = EnrollmentToken.objects.get(host_id=host["id"])
    assert raw not in (stored.token_hash, str(stored.__dict__))
    assert timedelta(minutes=29) < stored.expires_at - timezone.now() <= timedelta(minutes=30)
    # neither the audit trail nor any read of the host shows it again
    everything = json.dumps(list(AuditEvent.objects.values("detail", "target_id", "action")))
    assert raw not in everything and stored.token_hash not in everything
    assert raw not in api.get(f"/api/v1/models/agents.host/{host['id']}").content.decode()
    event = AuditEvent.objects.get(action="enrollment_token.issued")
    assert set(event.detail) == {"host_id", "expires_at"} and event.detail["host_id"] == host["id"]


def test_revoking_a_host_revokes_its_agent_at_once():
    api = api_as(make_admin())
    agent, client = make_agent()
    assert client.get("/agent/v1/tasks/next").status_code == 204
    response = api.post(
        f"/api/v1/models/agents.host/{agent.host_id}/actions/revoke", {}, format="json"
    )
    assert response.status_code == 200
    body = response.json()
    assert body["state"] == "revoked" and body["agent"]["status"] == "revoked"
    error_of(client.get("/agent/v1/tasks/next"), 401, "agent_revoked")
    event = AuditEvent.objects.get(action="host.revoked")
    assert event.detail == {"agent_id": str(agent.pk)}
    # revoking again is refused, changes and audits nothing; a revoked host takes no new tokens
    again = api.post(
        f"/api/v1/models/agents.host/{agent.host_id}/actions/revoke", {}, format="json"
    )
    assert again.status_code == 400
    assert "This server is already revoked." in again.content.decode()
    assert AuditEvent.objects.filter(action="host.revoked").count() == 1
    assert (
        api.post(
            f"/api/v1/models/agents.host/{agent.host_id}/actions/enrollment-tokens",
            {},
            format="json",
        ).status_code
        == 400
    )


def test_agent_status_is_derived_from_last_seen():
    api = api_as(make_admin())
    agent, _ = make_agent(last_seen=None)

    def status() -> str:
        return str(api.get(f"/api/v1/models/agents.host/{agent.host_id}").json()["agent"]["status"])

    assert status() == "never_seen"
    for seconds, expected in [(10, "online"), (89, "online"), (91, "stale"), (3600, "stale")]:
        Agent.objects.filter(pk=agent.pk).update(
            last_seen=timezone.now() - timedelta(seconds=seconds)
        )
        assert status() == expected


def test_the_host_view_reports_skew_warning_and_the_wrong_host_flag():
    api = api_as(make_admin())
    agent, _ = make_agent(clock_skew_ms=45_000, wrong_host=True)
    summary = api.get(f"/api/v1/models/agents.host/{agent.host_id}").json()["agent"]
    assert summary["clock_skew_seconds"] == 45 and summary["clock_skew_warning"]
    assert summary["wrong_host"] and "public_key" not in summary
    Agent.objects.filter(pk=agent.pk).update(clock_skew_ms=-29_000)
    assert not api.get(f"/api/v1/models/agents.host/{agent.host_id}").json()["agent"][
        "clock_skew_warning"
    ]


def test_only_an_administrator_may_use_the_host_api():
    admin_api = api_as(make_admin())
    host = create_host(admin_api)
    for user in (make_user("dev-no-grant"),):
        api = api_as(user)
        for method, url in [
            ("get", "/api/v1/models/agents.host/"),
            ("post", "/api/v1/models/agents.host/"),
            ("get", f"/api/v1/models/agents.host/{host['id']}"),
            ("post", f"/api/v1/models/agents.host/{host['id']}/actions/enrollment-tokens"),
            ("post", f"/api/v1/models/agents.host/{host['id']}/actions/revoke"),
        ]:
            response = (
                getattr(api, method)(url, {"name": "x"}, format="json")
                if method == "post"
                else api.get(url)
            )
            assert response.status_code == 403, (url, response.status_code)
    assert not EnrollmentToken.objects.exists()
    assert Host.objects.get(pk=host["id"]).state == "pending"
