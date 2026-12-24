"""Independent policy expectations plus forged valid requests pin every action's parity."""

from typing import Any
from unittest.mock import patch

import pytest
from django.db import transaction
from django.utils import timezone
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from base.accounts import services as accounts
from base.accounts.api import ApiTokenSerializer, GrantSerializer, ServiceAccountSerializer
from base.accounts.authority import AuthorityContext
from base.accounts.models import Grant, Role, User
from base.accounts.read_api import UserSerializer
from base.audit.models import AuditEvent
from base.tenancy.api import ClientSerializer, EnvironmentSerializer, ProjectSerializer
from base.tenancy.models import Client, Environment, Project
from base.tests.actions_helpers import ROLES, actor
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.tests.model_urls import model_url, token_url, tokens_of
from base.tests.operations_helpers import env_target
from base.tracking import track
from discovery import adoption
from discovery.api import ProposalSerializer, ResourceSerializer
from discovery.models import DriftProposal, Resource
from fleet.agents.api import HostSerializer
from fleet.agents.models import Host
from fleet.operations import approvals
from fleet.operations.api import OperationSerializer, with_plan_revision
from fleet.operations.models import Operation
from fleet.tests.agents_helpers import make_host
from fleet.tests.operations_helpers import create, set_state

from .discovery_access_helpers import seed_resource
from .m02_world import world as action_world  # noqa: F401  (fixture, requested by name)

pytestmark = [pytest.mark.django_db, pytest.mark.smoke]


def shown(serializer: Any, obj: Any, user: User) -> dict[str, Any]:
    request = Request(APIRequestFactory().get("/"))
    request.user = user
    context = {
        "request": request,
        "ctx": AuthorityContext.for_user(user, "view_inventory"),
        "adopt_ctx": adoption.adopt_context(user),
    }
    result: dict[str, Any] = serializer(obj, context=context).data["actions"]
    return result


def forged(user: User, method: str, url: str, body: Any = None) -> int:
    # Each verb sees the same representative object state; successful writes are rolled back.
    with transaction.atomic():
        response = getattr(api_as(user), method)(url, body or {}, format="json")
        transaction.set_rollback(True)
    status: int = response.status_code
    return status


def parity(decision: dict[str, Any], expected: bool, status: int) -> None:
    assert decision["allowed"] is expected
    assert decision["allowed"] == (200 <= status < 300), status
    refused = {"allowed", "reason", "hidden"} if status in {403, 404} else {"allowed", "reason"}
    # a refusal by role (403, or 404 out of reach) is marked hidden; one by state (409) never is
    assert set(decision) == ({"allowed"} if expected else refused), status


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("kind", ["client", "project", "environment"])
def test_tenancy_action_parity(world, role, kind):
    admin = make_admin("action-admin")
    user = actor(world, role, admin)
    client = Client.objects.create(name="Action client", slug="action-client")
    project = (
        Project.objects.create(client=client, name="Action project") if kind != "client" else None
    )
    obj: Any = client if kind == "client" else project
    if kind == "environment":
        assert project is not None
        obj = Environment.objects.create(
            client=client, project=project, name="Action env", kind="staging"
        )
    if role != "administrator":
        Grant.objects.create(
            user=user,
            role=Role.objects.get(
                key="developer" if role in {"adopter", "approver", "service_account"} else role
            ),
            client=client,
        )
    serializer = {
        "client": ClientSerializer,
        "project": ProjectSerializer,
        "environment": EnvironmentSerializer,
    }[kind]
    url = model_url(f"{kind}s/{obj.pk}")
    data = shown(serializer, obj, user)
    parity(data["edit"], role == "administrator", forged(user, "patch", url, {"name": "Edited"}))
    parity(data["delete"], role == "administrator", forged(user, "delete", url))
    Grant.objects.create(
        user=make_user("dependent"), role=Role.objects.get(key="developer"), **{kind: obj}
    )
    data = shown(serializer, obj, user)
    parity(data["delete"], False, forged(user, "delete", url))


@pytest.mark.parametrize("role", ROLES)
def test_host_action_parity(world, role):
    admin = make_admin("action-admin")
    user = actor(world, role, admin)
    host = make_host("action-host")
    for state in Host.State.values:
        host.state = state
        host.revoked_at = timezone.now() if state == "revoked" else None
        host.save(update_fields=["state", "revoked_at"])
        track(host, None)
        data = shown(HostSerializer, host, user)
        url = f"/api/v1/models/agents.host/{host.pk}"
        parity(
            data["edit"], role == "administrator", forged(user, "patch", url, {"name": "Edited"})
        )
        parity(
            data["enroll"],
            role == "administrator" and state != "revoked",
            forged(user, "post", url + "/actions/enrollment-tokens"),
        )
        parity(
            data["revoke"],
            role == "administrator" and state != "revoked",
            forged(user, "post", url + "/actions/revoke"),
        )


@pytest.mark.parametrize("role", ROLES)
def test_resource_action_parity(world, role):
    admin = make_admin("action-admin")
    user = actor(world, role, admin)
    host = make_host("action-host")
    for kind in ("database", "runtime"):
        resource = seed_resource(host, f"action-{kind}", world.envs["A1-stg"])
        resource.kind = kind
        for state in Resource.State.values:
            resource.state = state
            resource.save(update_fields=["kind", "state"])
            track(resource, None)
            data = shown(ResourceSerializer, resource, user)
            for verb, starts in (
                ("adopt", {"candidate", "rejected"}),
                ("edit", {"candidate", "adopted"}),
                ("reject", {"candidate"}),
                ("unadopt", {"adopted"}),
            ):
                expected = state in starts and (
                    role == "administrator" or (role == "adopter" and kind == "database")
                )
                payload = (
                    {"environment": world.envs["A1-stg"].pk}
                    if kind == "database" and verb in {"adopt", "edit"}
                    else {}
                )
                route = "accept" if verb == "adopt" else verb
                parity(
                    data[verb],
                    expected,
                    forged(
                        user,
                        "post",
                        f"/api/v1/models/discovery.resource/{resource.pk}/actions/{route}",
                        payload,
                    ),
                )


@pytest.mark.parametrize("role", ROLES)
def test_proposal_action_parity(world, role):
    admin = make_admin("action-admin")
    user = actor(world, role, admin)
    host = make_host("action-host")
    resource = seed_resource(host, "action-db", world.envs["A1-stg"])
    resource.kind = "database"
    resource.attributes = {"version": "19.0"}
    resource.save()
    proposal = DriftProposal.objects.create(
        resource=resource,
        scan=resource.last_scan,
        changes={"version": {"from": "19.0", "to": "20.0"}},
    )
    for state in DriftProposal.State.values:
        proposal.state = state
        proposal.save()
        for stale in (False, True):
            resource.attributes = {"version": "18.0" if stale else "19.0"}
            resource.save()
            proposal.resource = resource
            data = shown(ProposalSerializer, proposal, user)
            for verb in ("accept", "reject"):
                expected = (
                    state == "open"
                    and role in {"administrator", "adopter"}
                    and (verb == "reject" or not stale)
                )
                parity(
                    data[verb],
                    expected,
                    forged(
                        user,
                        "post",
                        f"/api/v1/models/discovery.driftproposal/{proposal.pk}/actions/{verb}",
                    ),
                )
    resource.state = "candidate"
    resource.save()
    track(resource, None)
    proposal.state = "open"
    proposal.save()
    proposal.resource = resource
    for verb, decision in shown(ProposalSerializer, proposal, user).items():
        parity(
            decision,
            False,
            forged(
                user, "post", f"/api/v1/models/discovery.driftproposal/{proposal.pk}/actions/{verb}"
            ),
        )


@pytest.mark.parametrize("role", ROLES)
def test_approval_action_parity(world, role):
    admin = make_admin("action-admin")
    user = actor(world, role, admin)
    operation = create(admin, [env_target(world.envs["A1-stg"])], "action-op")
    for state in Operation.State.values:
        set_state(Operation.objects.filter(pk=operation.pk), state)
        operation = with_plan_revision(Operation.objects.filter(pk=operation.pk)).get()
        data = shown(OperationSerializer, operation, user)
        expected = role in {"administrator", "approver"} and state in {
            "waiting_for_approval",
            "queued",
        }
        with patch.object(approvals, "check_approve", wraps=approvals.check_approve) as check:
            status = forged(
                user,
                "post",
                f"/api/v1/models/operations.operation/{operation.pk}/actions/approve",
                {"plan_revision": 1},
            )
        assert check.called
        parity(data["approve"], expected, status)
    operation.action_type = "host.discover"
    operation.state = "queued"
    operation.save()
    data = shown(OperationSerializer, operation, user)
    parity(
        data["approve"],
        False,
        forged(
            user,
            "post",
            f"/api/v1/models/operations.operation/{operation.pk}/actions/approve",
            {"plan_revision": 1},
        ),
    )


@pytest.mark.parametrize("role", ROLES)
def test_account_action_parity(world, role):
    admin = make_admin("action-admin")
    user = actor(world, role, admin)
    owner = make_user("action-owner")
    sa = accounts.create_service_account(admin, owner, "action-agent")
    token, _ = accounts.issue_api_token(admin, sa)
    for inactive in (False, True):
        sa.is_active = not inactive
        sa.save()
        track(sa, None)
        token.revoked_at = timezone.now() if inactive else None
        token.save()
        parity(
            shown(ServiceAccountSerializer, sa, user)["deactivate"],
            role == "administrator",
            forged(
                user, "post", f"/api/v1/models/accounts.serviceaccount/{sa.pk}/actions/deactivate"
            ),
        )
        parity(
            shown(ApiTokenSerializer, token, user)["revoke"],
            role == "administrator",
            forged(user, "delete", token_url(token.pk)),
        )
    grant = Grant.objects.get(user=admin, role__key="administrator")
    parity(
        shown(GrantSerializer, grant, user)["delete"],
        False,
        forged(user, "delete", f"/api/v1/models/accounts.grant/{grant.pk}"),
    )
    make_admin("action-spare")
    parity(
        shown(GrantSerializer, grant, user)["delete"],
        role == "administrator",
        forged(user, "delete", f"/api/v1/models/accounts.grant/{grant.pk}"),
    )


@pytest.mark.parametrize("role", ROLES)
def test_person_action_parity(world, role):
    admin = make_admin("action-admin")
    user = actor(world, role, admin)
    make_admin("action-spare")  # a second administrator: deactivating the first is allowed
    person = make_user("action-person")
    parity(
        shown(UserSerializer, person, user)["deactivate"],
        role == "administrator",
        forged(user, "post", f"/api/v1/models/accounts.user/{person.pk}/actions/deactivate"),
    )
    person.is_active = False
    person.save()
    parity(
        shown(UserSerializer, person, user)["reactivate"],
        role == "administrator",
        forged(user, "post", f"/api/v1/models/accounts.user/{person.pk}/actions/reactivate"),
    )
    person.set_unusable_password()
    person.save()
    track(person, None)
    parity(
        shown(UserSerializer, person, user)["send_invitation"],
        role == "administrator",
        forged(user, "post", f"/api/v1/models/accounts.user/{person.pk}/actions/send_invitation"),
    )
    if role != "service_account":  # the actor of that role is itself a service account
        own = shown(UserSerializer, user, user)
        assert own.get("deactivate", {}).get("allowed") is False


@pytest.mark.parametrize("role", ["administrator", "developer"])
def test_reading_actions_never_audits(role, request):
    w = request.getfixturevalue("action_world")
    api = api_as(w.admin if role == "administrator" else w.a.dev)
    before = AuditEvent.objects.count()
    for kind in (
        "clients",
        "projects",
        "environments",
        "hosts",
        "resources",
        "proposals",
        "operations",
        "grants",
        "service-accounts",
        "tokens",
    ):
        if role != "administrator" and kind in {
            "hosts",
            "grants",
            "service-accounts",
            "tokens",
        }:
            continue
        response = api.get(tokens_of(w.a.sa["id"]) if kind == "tokens" else model_url(kind))
        assert response.status_code == 200
        for row in response.json()["results"]:
            assert "actions" in row
            if kind in {"clients", "projects", "environments", "hosts", "resources", "operations"}:
                assert api.get(model_url(f"{kind}/{row['id']}")).status_code == 200
    assert AuditEvent.objects.count() == before
