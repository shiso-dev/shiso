"""C3, who may scan and who sees what (decisions 0049, 0053, 0054). No processes: the API and the
operation service, with a developer whose role gains `discover_hosts` only when an administrator
changes the `RoleCapability` row (there is no API for that yet; carry-forward to M05/M16)."""

import uuid
from typing import Any

import pytest
from django.core.exceptions import ValidationError

from base.accounts import services as account_services
from base.accounts.models import Grant, Role, User
from base.tests.authority_helpers import world as world
from base.tests.discovery_access_helpers import set_developer_level
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from discovery.models import DriftProposal, Relation
from fleet.operations import services
from fleet.operations.models import Operation
from fleet.tests.agents_helpers import make_host

from .discovery_access_helpers import seed_resource

pytestmark = pytest.mark.django_db
URL = "/api/v1/models/operations.operation/"
ACTION = "host.discover"


def dev(name: str, **scope: Any) -> User:
    user = make_user(name)
    Grant.objects.create(user=user, role=Role.objects.get(key="developer"), **scope)
    return user


def scan_request(host_id: int) -> dict[str, Any]:
    return {
        "action_type": ACTION, "action_version": 1, "arguments": {},
        "targets": [{"type": "host", "id": host_id}],
    }  # fmt: skip


def post_scan(user: User, host_id: int) -> Any:
    return api_as(user).post(
        URL, scan_request(host_id), format="json", HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex
    )


def names(user: User) -> set[str]:
    response = api_as(user).get("/api/v1/models/discovery.resource/")
    assert response.status_code == 200
    return {r["name"] for r in response.json()["results"]}


def test_without_discover_hosts_a_developer_cannot_scan_target_or_list_hosts(world):
    host, user = make_host("h1"), dev("d1", client=world.a)
    assert post_scan(user, host.pk).status_code == 400  # the host is unknown to this caller
    assert not Operation.objects.filter(action_type=ACTION).exists()
    assert api_as(user).get("/api/v1/models/agents.host/").status_code == 403
    assert api_as(user).get(f"/api/v1/models/agents.host/{host.pk}").status_code == 403
    assert api_as(user).get("/api/v1/models/discovery.scan/").status_code == 403


def test_after_an_administrator_raises_the_role_the_same_developer_can(world):
    host, user = make_host("h1"), dev("d1", client=world.a)
    assert post_scan(user, host.pk).status_code == 400
    set_developer_level("all")
    response = post_scan(user, host.pk)
    assert response.status_code == 202, response.content
    operation = Operation.objects.get(action_type=ACTION)
    assert (operation.state, operation.targets) == ("queued", [{"type": "host", "id": host.pk}])
    assert api_as(user).get("/api/v1/models/agents.host/").status_code == 200
    assert api_as(user).get("/api/v1/models/discovery.scan/").status_code == 200
    # still read only: hosts are written by administrators
    assert (
        api_as(user).post("/api/v1/models/agents.host/", {"name": "x"}, format="json").status_code
        == 403
    )


def test_a_host_is_only_the_target_of_actions_that_take_one_host(world):
    admin, host = make_admin("boss"), make_host("h1")
    with pytest.raises(ValidationError):
        services.create_operation(
            admin, action_type="noop.echo", action_version=1, arguments={"message": "x"},
            targets=[{"type": "host", "id": host.pk}], idempotency_key="k",
        )  # fmt: skip
    with pytest.raises(ValidationError):  # and a scan takes exactly one host, nothing else
        services.create_operation(
            admin, action_type=ACTION, action_version=1, arguments={},
            targets=[{"type": "client", "id": world.a.pk}], idempotency_key="k2",
        )  # fmt: skip


def test_a_missing_host_looks_the_same_as_one_the_caller_may_not_scan(world):
    set_developer_level("all")
    assert post_scan(dev("d1", client=world.a), 999999).status_code == 400


def test_a_service_account_follows_its_owner(world):
    admin, owner = make_admin("boss"), dev("owner", client=world.a)
    sa = account_services.create_service_account(admin, owner, "ci")
    account_services.create_grant(admin, sa, Role.objects.get(key="developer"), world.a)
    host = make_host("h1")
    assert post_scan(sa, host.pk).status_code == 400
    set_developer_level("all")
    assert post_scan(sa, host.pk).status_code == 202
    owner.grants.all().delete()  # the owner loses the role, so does the account
    assert post_scan(sa, host.pk).status_code == 400


def test_inventory_is_seen_through_view_inventory_and_grants_only(world):
    host = make_host("h1")
    mine = seed_resource(host, "mine", world.envs["A1-stg"])
    theirs = seed_resource(host, "theirs", world.envs["B1-stg"])
    candidate = seed_resource(host, "candidate")
    scan = mine.last_scan
    Relation.objects.create(kind="serves", source=mine, target=candidate, basis="x", last_scan=scan)
    proposal = DriftProposal.objects.create(resource=mine, scan=scan, changes={})
    DriftProposal.objects.create(resource=theirs, scan=scan, changes={})
    admin, plain = make_admin("boss"), dev("plain", client=world.a)
    other, nothing = dev("other", client=world.b), make_user("nogrant")

    assert names(admin) == {"mine", "theirs", "candidate"}
    assert names(plain) == {"mine"}  # linked to an environment in scope; no candidates
    assert names(other) == {"theirs"}
    assert names(nothing) == set()
    assert api_as(plain).get(f"/api/v1/models/discovery.resource/{theirs.pk}").status_code == 404
    assert api_as(plain).get(f"/api/v1/models/discovery.resource/{candidate.pk}").status_code == 404
    assert api_as(plain).get(f"/api/v1/models/discovery.resource/{mine.pk}").status_code == 200
    assert [
        p["id"]
        for p in api_as(plain).get("/api/v1/models/discovery.driftproposal/").json()["results"]
    ] == [proposal.pk]
    assert (
        api_as(plain).get("/api/v1/models/discovery.relation/").json()["results"] == []
    )  # one end is hidden
    set_developer_level("all")  # now the developer also reviews what scans found
    assert names(plain) == {"mine", "candidate"}  # unlinked candidates, never other clients' data
    assert len(api_as(plain).get("/api/v1/models/discovery.relation/").json()["results"]) == 1
