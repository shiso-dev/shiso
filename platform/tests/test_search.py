"""Global search must never find more than the matching scoped list can disclose."""

import re
from collections import Counter
from unittest.mock import patch

import pytest
from django.core.cache import cache
from rest_framework.response import Response

from base.accounts.models import Grant, Role
from base.tenancy.models import Environment
from base.tests.invitations_grants_helpers import api_as, make_user
from base.tests.list_endpoints_helpers import rows
from base.tests.model_urls import model_url
from discovery.models import Resource
from discovery.tests.list_endpoints_helpers import seed_page
from discovery.tests.m02_world import world as world
from fleet.operations.models import Operation, OperationTarget
from fleet.operations.read_api import STATUS_WORDS
from shiso.search import KINDS

pytestmark = pytest.mark.django_db
URL = "/api/v1/search"


@pytest.mark.parametrize("role", ["developer", "functional_consultant"])
def test_search_scoped_world_and_hidden_values(world, role):
    user = make_user(f"search-{role}")
    Grant.objects.create(user=user, role=Role.objects.get(key=role), client_id=world.a.client["id"])
    api = api_as(user)
    runtime = Resource.objects.get(pk=world.a.resource_id)
    runtime.attributes = {"db_name": "secret_runtime_selector", "dbfilter": "^beta_prod$"}
    runtime.derived = {"databases": ["beta_prod"], "scope": []}
    runtime.save()
    for query in (world.marker, "secret_runtime_selector", "beta_prod"):
        response = api.get(URL, {"q": query})
        assert response.status_code == 200
        assert response.json() == {"results": []}
    hits = api.get(URL, {"q": world.a.client["name"]}).json()["results"]
    kinds = {"project", "environment", "client", "resource", "operation"}
    assert {r["kind"] for r in hits} == kinds
    # An operation is found here by the name its list shows: of what it applies to.
    assert all(world.a.client["name"] in r["label"] for r in hits if r["kind"] == "operation")
    assert world.marker not in str(hits)
    assert all(r["kind"] != "host" for r in hits)
    env = next(r for r in hits if r["kind"] == "environment")
    assert env["context"] == f"{world.a.project['name']} · {world.a.client['name']}"
    # An environment opens inside its project's workspace (decision 0120).
    project_id = world.a.project["id"]
    assert env["route"] == f"/projects/{project_id}?view=workspace&child={env['id']}"
    for kind, route, _ in KINDS:
        if kind in ("host", "setting"):
            assert api.get(model_url(route)).status_code == 403
            continue
        listed = rows(api, model_url(route), {"search": world.a.client["name"]})["results"]
        assert {str(r["id"]) for r in hits if r["kind"] == kind} <= {str(r["id"]) for r in listed}


@pytest.mark.parametrize("value", [None, "", "a", " a ", "  "])
def test_search_minimum(world, value):
    response = api_as(world.admin).get(URL, {} if value is None else {"q": value})
    assert response.status_code == 400 and "q" in response.json()


def test_search_caps_all_six_kinds_and_canonical_routes(world):
    for case in ("clients", "projects", "environments", "hosts", "resources", "operations"):
        seed_page(case, world)
    # Operations are searched by the name of what they apply to, not their private idempotency key
    # or anything else stored with a target.
    env = Environment.objects.filter(name__startswith="Zebra").first()
    assert env is not None
    for operation in Operation.objects.filter(target_rows=None):
        targets = [{"type": "environment", "id": env.pk, "note": "Quokka"}]
        Operation.objects.filter(pk=operation.pk).update(targets=targets)
        OperationTarget.objects.create(
            operation=operation, target_environment=env, client_id=env.client_id
        )
    api = api_as(world.admin)
    assert api.get(URL, {"q": "Quokka"}).json() == {"results": []}
    response = api.get(URL, {"q": "Zebra"})
    assert response.status_code == 200
    hits = response.json()["results"]
    assert Counter(r["kind"] for r in hits) == {k: 10 for k, _, _ in KINDS if k != "setting"}
    # An operation reads as on every other screen, not by its stored codes.
    said = {(r["label"], r["context"]) for r in hits if r["kind"] == "operation"}
    shown = {
        (
            api.get(f"/api/v1/models/operations.operation/{o.pk}").json()["title"],
            STATUS_WORDS[o.state],
        )
        for o in Operation.objects.filter(
            pk__in=[r["id"] for r in hits if r["kind"] == "operation"]
        )
    }
    assert said and said <= shown
    routes = {kind: route for kind, route, _ in KINDS}
    for hit in hits:
        if hit["kind"] == "environment":  # opens inside its project workspace (0120)
            assert re.fullmatch(rf"/projects/\d+\?view=workspace&child={hit['id']}", hit["route"])
            continue
        assert hit["route"] == f"/{routes[hit['kind']]}/{hit['id']}"
        assert set(hit) == {"kind", "id", "label", "context", "route"}


def test_search_throttle_shared_cache_and_per_user(world):
    api = api_as(world.admin)
    with patch("shiso.search.SearchView.get", return_value=Response({"results": []})):
        for _ in range(60):
            assert api.get(URL, {"q": "nope"}).status_code == 200
        denied = api_as(world.admin).get(URL, {"q": "nope"})
        assert denied.status_code == 429 and "Retry-After" in denied
        assert api_as(world.approver).get(URL, {"q": "nope"}).status_code == 200
    assert cache.get(f"throttle_global_search_{world.admin.pk}") is not None


def test_search_uses_stub_inventory_visibility(world):
    from discovery.tests.discovery_adoption_helpers import Ctx

    c = Ctx()
    c.adopt_f2()
    for role in ("developer", "functional_consultant"):
        user = make_user(f"stub-search-{role}")
        Grant.objects.create(user=user, role=Role.objects.get(key=role), client=c.a)
        api = api_as(user)
        for value in ("beta_prod", "filestore/beta_prod"):
            response = api.get(URL, {"q": value})
            assert response.status_code == 200
            assert response.json() == {"results": []}
        hits = api.get(URL, {"q": "acme_main"}).json()["results"]
        assert hits
