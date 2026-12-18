"""MOD0 part 3a: what the server itself sends names the generic model route (decision 0154)."""

from typing import Any

import pytest

from base.tests.approvals_helpers import grant
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.tests.operations_helpers import client_target
from base.view_engine.registry import declarations
from fleet.operations.api import OPERATION_API

from .operations_helpers import create

pytestmark = pytest.mark.django_db

GENERIC = "/api/v1/models/operations.operation"


def generic_models() -> list[Any]:
    return [d for d in declarations().values() if getattr(d.view, "api", None) is not None]


def test_every_declared_endpoint_is_the_generic_route_of_its_model():
    found = generic_models()
    assert len(found) >= 9
    assert {d.endpoint for d in found} == {f"/api/v1/models/{d.view.api.slug}/" for d in found}
    for d in found:
        assert d.endpoint == f"/api/v1/models/{d.view.api.slug}/", d.model


def test_a_workspace_landing_link_is_the_generic_route():
    landings = [
        d.workspace.landing for d in declarations().values() if d.workspace and d.workspace.landing
    ]
    assert landings
    assert all(link.startswith("/api/v1/models/") for link in landings), landings


def test_the_views_payload_and_its_actions_carry_the_generic_endpoint(world):
    api = api_as(make_admin())
    payload = api.get("/api/v1/views/tenancy.Project").json()
    assert payload["resource"]["endpoint"] == "/api/v1/models/tenancy.project/"
    assert all(a["endpoint"].startswith("/api/v1/models/") for a in payload["actions"])


def test_the_list_envelope_links_stay_on_the_generic_route(world):
    api = api_as(make_admin())
    page = api.get("/api/v1/models/tenancy.environment/", {"page_size": 1}).json()
    assert page["next"] and "/api/v1/models/tenancy.environment/" in page["next"]


def test_an_operation_create_sends_the_generic_status_link(world):
    api = api_as(make_admin())
    payload = {
        "action_type": "noop.echo",
        "action_version": 1,
        "targets": [client_target(world.a)],
        "arguments": {"message": "hi"},
    }
    response = api.post(f"{GENERIC}/", payload, format="json", HTTP_IDEMPOTENCY_KEY="k3a")
    data = response.json()
    assert data["status_url"] == f"{GENERIC}/{data['id']}"
    assert response["Location"] == data["status_url"]
    assert api.get(data["status_url"]).status_code == 200
    assert OPERATION_API.slug in data["status_url"]


def test_a_scoped_role_following_a_server_link_reaches_nothing_outside_its_scope(world):
    dev, other = make_user("dev"), make_admin()
    grant(dev, "developer", client=world.a)
    mine = create(dev, [client_target(world.a)], "mine")
    foreign = create(other, [client_target(world.b)], "foreign")
    api = api_as(dev)
    link = api.get(f"{GENERIC}/{mine.pk}").json()["status_url"]
    assert link == f"{GENERIC}/{mine.pk}" and api.get(link).status_code == 200
    listed = {row["id"] for row in api.get(link.rsplit("/", 1)[0] + "/").json()["results"]}
    assert str(mine.pk) in listed and str(foreign.pk) not in listed
    assert api.get(f"{GENERIC}/{foreign.pk}").status_code == 404
