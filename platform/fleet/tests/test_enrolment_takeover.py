"""A person who may add servers cannot replace a working server's agent (market review SEC-1,
decision 0185 point 3). Through the real API and the real enrol endpoint."""

import uuid
from typing import Any

import pytest
from rest_framework.test import APIClient

from base.accounts import action_reasons as reasons
from base.accounts.models import PersonCapability, User
from base.audit.models import AuditEvent
from base.tests.agents_helpers import MACHINE_ID, AgentClient, error_of, public_b64
from base.tests.authority_helpers import world as world  # noqa: F401  (the fixture)
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tests.u6c1_permissions_helpers import dev
from base.tracking import track
from fleet.agents import services
from fleet.agents.models import Agent, EnrollmentToken

from .agents_helpers import make_agent, make_host

pytestmark = pytest.mark.django_db

HOSTS = "/api/v1/models/agents.host"
EVIL_MACHINE = "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"


def server_adder(world: Any) -> User:
    user = dev(world, f"adder{uuid.uuid4().hex[:6]}")
    for capability in ("add_servers", "discover_hosts"):  # discover_hosts lets them read hosts
        PersonCapability.objects.create(user=user, capability=capability, level="all")
    return User.objects.get(pk=user.pk)


def issue(api: APIClient, host_id: int) -> Any:
    return api.post(f"{HOSTS}/{host_id}/actions/enrollment-tokens", {}, format="json")


def redeem(raw: str, machine_id: str = EVIL_MACHINE) -> tuple[Any, AgentClient]:
    attacker = AgentClient("enroll")
    body = {
        "token": raw, "public_key": public_b64(attacker.key), "machine_id": machine_id,
        "agent_version": "9.9.9", "protocol": {"min": 1, "max": 1},
    }  # fmt: skip
    return attacker.post("/agent/v1/enroll", body), attacker


def assert_working_agent_untouched(agent: Agent) -> None:
    agent.refresh_from_db()
    assert agent.revoked_at is None
    assert agent.host.machine_id == MACHINE_ID
    assert Agent.objects.filter(host=agent.host, revoked_at__isnull=True).count() == 1
    assert not AuditEvent.objects.filter(action="agent.reenrolled").exists()


def test_a_server_adder_cannot_get_a_token_for_an_enrolled_host(world):
    agent, _ = make_agent()
    response = issue(api_as(server_adder(world)), agent.host_id)
    assert response.status_code == 403, response.content
    assert reasons.ADMINISTRATOR in response.content.decode()
    assert not EnrollmentToken.objects.exists()
    assert not AuditEvent.objects.filter(action="enrollment_token.issued").exists()
    assert_working_agent_untouched(agent)


def test_the_host_view_refuses_enrolling_for_a_server_adder_and_allows_it_for_an_administrator(
    world,
):
    agent, _ = make_agent()
    url = f"{HOSTS}/{agent.host_id}"
    refused = api_as(server_adder(world)).get(url).json()["actions"]["enroll"]
    assert refused["allowed"] is False and refused["reason"] == reasons.ADMINISTRATOR
    assert api_as(make_admin()).get(url).json()["actions"]["enroll"]["allowed"] is True


def test_a_token_a_server_adder_issued_before_the_host_was_enrolled_cannot_replace_its_agent(world):
    """The second path: the token is requested while the host is pending, then spent after a
    working agent exists. The replacement is refused when the token is redeemed."""
    adder = server_adder(world)
    host = make_host()
    raw = issue(api_as(adder), host.pk).json()["token"]
    agent, _ = make_agent(host=host)  # the legitimate agent enrols first
    host.state, host.machine_id = "enrolled", MACHINE_ID
    host.save()
    track(host, None)

    response, _ = redeem(raw)
    assert response.status_code == 401
    error_of(response, 401, "invalid_enrollment_token")
    assert_working_agent_untouched(agent)
    assert not EnrollmentToken.objects.get(host=host).used_at


def test_the_service_refuses_too_not_only_the_route(world):
    agent, _ = make_agent()
    with pytest.raises(Exception) as caught:
        services.issue_enrollment_token(server_adder(world), agent.host)
    assert reasons.ADMINISTRATOR in str(caught.value)
    assert not EnrollmentToken.objects.exists()


def test_an_administrator_may_still_replace_the_agent_of_an_enrolled_host(world):
    admin = make_admin(f"adm{uuid.uuid4().hex[:6]}")
    old, _ = make_agent()
    response = issue(api_as(admin), old.host_id)
    assert response.status_code == 201, response.content
    redeemed, _ = redeem(response.json()["token"], machine_id=MACHINE_ID)
    assert redeemed.status_code == 200, redeemed.content
    old.refresh_from_db()
    assert old.revoked_at is not None
    assert AuditEvent.objects.get(action="agent.reenrolled").actor_id == admin.pk


def test_a_server_adder_still_enrols_a_fresh_host(world):
    adder = server_adder(world)
    api = api_as(adder)
    created = api.post(f"{HOSTS}/", {"name": "web-1"}, format="json")
    assert created.status_code == 201, created.content
    host_id = created.json()["id"]
    assert api.get(f"{HOSTS}/{host_id}").json()["actions"]["enroll"]["allowed"] is True
    response = issue(api, host_id)
    assert response.status_code == 201, response.content
    redeemed, _ = redeem(response.json()["token"], machine_id=MACHINE_ID)
    assert redeemed.status_code == 200, redeemed.content
    assert AuditEvent.objects.filter(action="agent.enrolled").count() == 1
    assert not AuditEvent.objects.filter(action="agent.reenrolled").exists()
