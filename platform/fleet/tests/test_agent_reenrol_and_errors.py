"""A4: the audited lost-key re-enrolment, and the contract's JSON for unhandled failures."""

import json
import logging
import uuid
from typing import Any

import pytest
from django.test import RequestFactory
from rest_framework.test import APIClient

from base.audit.models import AuditEvent
from base.tests.agents_helpers import ERROR_SCHEMA, MACHINE_ID, AgentClient, error_of, public_b64
from base.tests.invitations_grants_helpers import make_admin
from fleet.agents import services
from fleet.agents.models import Agent
from fleet.controllers import agent_views as views

from .agents_helpers import make_agent, make_host

pytestmark = pytest.mark.django_db

NEW_MACHINE_ID = "fedcba9876543210fedcba9876543210"


def reenrol(host: Any, admin: Any, machine_id: str) -> tuple[Any, AgentClient]:
    _, raw = services.issue_enrollment_token(admin, host)
    fresh = AgentClient("enroll")
    body = {
        "token": raw, "public_key": public_b64(fresh.key), "machine_id": machine_id,
        "agent_version": "0.2.0", "protocol": {"min": 1, "max": 1},
    }  # fmt: skip
    response = fresh.post("/agent/v1/enroll", body)
    assert response.status_code == 200, response.content
    return response, fresh


def test_re_enrolling_an_enrolled_host_is_its_own_audit_action_with_both_machine_ids():
    admin = make_admin(f"adm{uuid.uuid4().hex[:6]}")
    old, _ = make_agent()
    response, _ = reenrol(old.host, admin, NEW_MACHINE_ID)
    new = Agent.objects.get(pk=response.json()["agent_id"])

    assert not AuditEvent.objects.filter(action="agent.enrolled").exists()
    event = AuditEvent.objects.get(action="agent.reenrolled")
    assert event.actor_id == admin.pk  # the token's creator, not "system"
    assert (event.target_type, event.target_id) == ("agents.agent", str(new.pk))
    assert event.detail == {
        "host_id": old.host_id,
        "agent_id": str(new.pk),
        "agent_version": "0.2.0",
        "old_agent_id": str(old.pk),
        "old_machine_id": MACHINE_ID,
        "new_machine_id": NEW_MACHINE_ID,
        "machine_id_changed": True,
    }
    old.refresh_from_db()
    assert old.revoked_at is not None
    old.host.refresh_from_db()
    assert old.host.machine_id == NEW_MACHINE_ID


def test_re_enrolling_on_the_same_machine_says_so():
    admin = make_admin(f"adm{uuid.uuid4().hex[:6]}")
    old, _ = make_agent()
    reenrol(old.host, admin, MACHINE_ID)
    detail = AuditEvent.objects.get(action="agent.reenrolled").detail
    assert detail["machine_id_changed"] is False and detail["old_machine_id"] == MACHINE_ID


def test_a_first_enrolment_is_still_agent_enrolled_and_the_repeat_adds_nothing():
    admin = make_admin(f"adm{uuid.uuid4().hex[:6]}")
    host = make_host()
    response, fresh = reenrol(host, admin, MACHINE_ID)
    assert AuditEvent.objects.filter(action="agent.enrolled").count() == 1
    assert not AuditEvent.objects.filter(action="agent.reenrolled").exists()
    assert response.json()["agent_id"] == str(Agent.objects.get(host=host).pk)


# --- unhandled failures on /agent/v1/ ------------------------------------------------------------


@pytest.mark.parametrize("debug", [False, True])
def test_an_unhandled_exception_on_an_agent_endpoint_is_the_contracts_json(
    monkeypatch, settings, caplog, debug
):
    settings.DEBUG = debug  # a stack trace page must not appear even then
    _, client = make_agent()

    def boom(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("secret internal detail /srv/app/agents/tasks.py")

    monkeypatch.setattr(services, "record_heartbeat", boom)
    body = {
        "agent_version": "0.1.0", "machine_id": MACHINE_ID, "protocol": {"min": 1, "max": 1},
        "clock_skew_ms": 0, "unfinished": [],
    }  # fmt: skip
    with caplog.at_level(logging.ERROR, logger="fleet.controllers.agent_views"):
        response = client.post("/agent/v1/heartbeat", body)
    error = error_of(response, 500, "internal_error")
    assert response["Content-Type"].startswith("application/json")
    text = response.content.decode()
    assert "secret internal detail" not in text and "Traceback" not in text
    assert error["message"]
    # the operator still gets the traceback, in the log
    assert any(
        r.exc_info and "secret internal detail" in str(r.exc_info[1]) for r in caplog.records
    )


def test_a_failure_before_any_view_runs_is_also_json():
    request = RequestFactory().get("/agent/v1/tasks/next")
    response = views.server_error(request)
    assert response.status_code == 500 and response["Shiso-Agent-Protocol"] == "1"
    document = json.loads(response.content)
    assert (
        list(ERROR_SCHEMA.iter_errors(document)) == []
        and document["error"]["code"] == "internal_error"
    )


def test_other_paths_keep_djangos_500_page():
    response = views.server_error(RequestFactory().get("/api/v1/models/agents.host/"))
    assert response.status_code == 500 and b"Server Error" in response.content
    assert not response["Content-Type"].startswith("application/json")


def test_django_404_and_403_stay_404_and_403_on_agent_views():
    from django.core.exceptions import PermissionDenied
    from django.http import Http404

    assert views.agent_exception_handler(Http404(), {}).status_code == 404  # type: ignore[union-attr]
    assert views.agent_exception_handler(PermissionDenied(), {}).status_code == 403  # type: ignore[union-attr]


def test_the_admin_api_is_untouched_by_the_agent_error_handler(monkeypatch):
    # an unhandled error on /api/ still propagates to Django (no agent JSON there)
    admin = make_admin(f"adm{uuid.uuid4().hex[:6]}")
    api = APIClient(raise_request_exception=False)
    api.force_authenticate(admin)

    def boom(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("x")

    monkeypatch.setattr(services, "create_host", boom)
    response = api.post("/api/v1/models/agents.host/", {"name": "h"}, format="json")
    assert response.status_code == 500 and b'"internal_error"' not in response.content
