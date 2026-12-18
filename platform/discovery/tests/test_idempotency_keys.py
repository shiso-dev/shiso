"""U5r3c1: the Idempotency-Key on every route that creates or starts work (decision 0133)."""

import importlib
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from base.accounts import idempotency
from base.accounts.models import Grant, IdempotencyRecord, User
from base.tenancy.models import Client, Environment, Project
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from fleet.agents.models import Host
from fleet.operations import approvals

from .discovery_adoption_helpers import Ctx, res

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _no_production_code(monkeypatch):
    """These tests are about approval mechanics, not the production code (own tests for that)."""
    monkeypatch.setattr(approvals, "involves_production", lambda operation: False)


# Every honoured route: where its handler lives. A route added without the decorator, or a
# decorator removed, fails test_every_honoured_route_is_decorated.
HONOURED = [
    "base.accounts.people_api:InvitationViewSet.create",
    "base.accounts.people_api:GrantViewSet.create",
    "base.accounts.people_api:ServiceAccountViewSet.create",
    "base.accounts.people_api:ApiTokenViewSet.create",
    "base.accounts.people_api:UserViewSet.create",
    "base.accounts.scoping:ScopedModelViewSet.create",
    "fleet.agents.api:HostViewSet.create",
    "fleet.operations.api:OperationViewSet.create",
    "base.view_engine.model_api:DeclaredModelViewSet.run_action",
    "shiso.interface_preferences:NavigationEntriesView.post",
    "base.view_engine.saved_filters:SavedFilterViewSet.create",
]


@pytest.mark.parametrize("path", HONOURED)
def test_every_honoured_route_is_decorated(path):
    module, dotted = path.split(":")
    obj: Any = importlib.import_module(module)
    for part in dotted.split("."):
        obj = getattr(obj, part)
    assert getattr(obj, "idempotent", False), path


def key(value: str) -> dict[str, Any]:
    return {"HTTP_IDEMPOTENCY_KEY": value}


@pytest.fixture
def admin() -> User:
    return make_admin()


@pytest.fixture
def acme() -> Client:
    return Client.objects.create(name="Acme", slug="acme")


Route = tuple[str, dict[str, Any], Callable[[], int], dict[str, Any]]


def routes(admin: User, acme: Client) -> dict[str, Route]:
    """name -> (url, body, row counter, a different body for the same route)."""
    project = Project.objects.create(client=acme, name="P")
    owner = make_user("owner")
    dev = "developer"
    return {
        "client": (
            "/api/v1/models/tenancy.client/",
            {"name": "Zed", "slug": "zed"},
            Client.objects.count,
            {"name": "Zee", "slug": "zee"},
        ),
        "project": (
            "/api/v1/models/tenancy.project/",
            {"client": acme.pk, "name": "Web"},
            Project.objects.count,
            {"client": acme.pk, "name": "Api"},
        ),
        "environment": (
            "/api/v1/models/tenancy.environment/",
            {"project": project.pk, "name": "stg", "kind": "staging"},
            Environment.objects.count,
            {"project": project.pk, "name": "prod", "kind": "production"},
        ),
        "host": (
            "/api/v1/models/agents.host/",
            {"name": "web-1"},
            Host.objects.count,
            {"name": "web-2"},
        ),
        "invitation": (
            "/api/v1/models/accounts.invitation/",
            {"email": "n@example.com", "username": "newbie"},
            User.objects.count,
            {"email": "m@example.com", "username": "other"},
        ),
        "grant": (
            "/api/v1/models/accounts.grant/",
            {"user": owner.pk, "role": dev, "client": acme.pk},
            Grant.objects.count,
            {"user": admin.pk, "role": dev, "client": acme.pk},
        ),
        "service-account": (
            "/api/v1/models/accounts.serviceaccount/",
            {"name": "ci", "owner": owner.pk},
            User.objects.count,
            {"name": "ci2", "owner": owner.pk},
        ),
        "navigation-entry": (
            "/api/v1/navigation-entries",
            {"kind": "project", "object_id": project.pk},
            lambda: admin.navigation_entries.count(),
            {"kind": "project", "object_id": project.pk + 1},
        ),
    }


ROUTE_NAMES = [
    "client", "project", "environment", "host", "invitation", "grant", "service-account",
    "navigation-entry",
]  # fmt: skip


@pytest.mark.parametrize("name", ROUTE_NAMES)
def test_replay_returns_the_first_response_and_creates_nothing(admin, acme, name):
    url, body, count, _ = routes(admin, acme)[name]
    api = api_as(admin)
    first = api.post(url, body, format="json", **key("k1"))
    assert first.status_code in (200, 201), first.content
    rows = count()
    again = api.post(url, body, format="json", **key("k1"))
    assert (again.status_code, again.json()) == (first.status_code, first.json())
    assert again["Idempotent-Replayed"] == "true"
    assert count() == rows


@pytest.mark.parametrize("name", ROUTE_NAMES)
def test_same_key_with_a_different_body_is_409_and_creates_nothing(admin, acme, name):
    url, body, count, other = routes(admin, acme)[name]
    api = api_as(admin)
    assert api.post(url, body, format="json", **key("k1")).status_code in (200, 201)
    rows = count()
    changed = api.post(url, other, format="json", **key("k1"))
    assert changed.status_code == 409
    assert changed.json()["detail"] == "This Idempotency-Key was used with a different request."
    assert count() == rows


def test_a_second_user_with_the_same_key_is_independent(admin, acme):
    url, body, _, _ = routes(admin, acme)["client"]
    assert api_as(admin).post(url, body, format="json", **key("k1")).status_code == 201
    reply = api_as(make_admin("boss2")).post(
        url, {"name": "Other", "slug": "other"}, format="json", **key("k1")
    )
    assert reply.status_code == 201 and "Idempotent-Replayed" not in reply
    assert IdempotencyRecord.objects.filter(key="k1").count() == 2


def test_without_a_key_a_route_works_as_before_and_stores_nothing(admin, acme):
    url, body, _, _ = routes(admin, acme)["client"]
    assert api_as(admin).post(url, body, format="json").status_code == 201
    assert IdempotencyRecord.objects.count() == 0


@pytest.mark.parametrize("bad", ["", "   ", "x" * 201])
def test_a_bad_key_is_400_and_runs_nothing(admin, acme, bad):
    url, body, count, _ = routes(admin, acme)["client"]
    rows = count()
    assert api_as(admin).post(url, body, format="json", **key(bad)).status_code == 400
    assert count() == rows


def test_a_key_of_200_characters_is_accepted(admin, acme):
    url, body, _, _ = routes(admin, acme)["client"]
    assert api_as(admin).post(url, body, format="json", **key("x" * 200)).status_code == 201


def test_a_failed_request_is_not_remembered_and_runs_again(admin, acme):
    url, body, _, _ = routes(admin, acme)["client"]
    api = api_as(admin)
    assert api.post(url, {"name": ""}, format="json", **key("k1")).status_code == 400
    assert IdempotencyRecord.objects.count() == 0
    retry = api.post(url, {"name": ""}, format="json", **key("k1"))
    assert retry.status_code == 400 and "Idempotent-Replayed" not in retry
    assert api.post(url, body, format="json", **key("k1")).status_code == 201


def test_a_server_error_is_not_cached_as_a_success(admin, acme, monkeypatch):
    from rest_framework import mixins

    url, body, _, _ = routes(admin, acme)["client"]
    api = APIClient(raise_request_exception=False)
    api.force_authenticate(admin)

    def boom(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("boom")

    with monkeypatch.context() as patch:
        patch.setattr(mixins.CreateModelMixin, "perform_create", boom)
        assert api.post(url, body, format="json", **key("k1")).status_code == 500
    assert IdempotencyRecord.objects.count() == 0
    assert api.post(url, body, format="json", **key("k1")).status_code == 201


def test_a_one_time_secret_is_replayed_but_not_stored_in_clear(admin, acme):
    url, body, _, _ = routes(admin, acme)["invitation"]
    api = api_as(admin)
    first = api.post(url, body, format="json", **key("k1")).json()
    again = api.post(url, body, format="json", **key("k1")).json()
    assert again["activation_url"] == first["activation_url"]
    stored = IdempotencyRecord.objects.get(key="k1").payload
    assert first["activation_url"].rsplit("/", 1)[-1] not in stored


def test_the_service_account_token_is_minted_once(admin):
    api = api_as(admin)
    sa = api.post(
        "/api/v1/models/accounts.serviceaccount/", {"name": "ci", "owner": admin.pk}, format="json"
    ).json()["id"]
    url = "/api/v1/models/accounts.apitoken/"
    first = api.post(url, {"service_account": sa}, format="json", **key("t1"))
    again = api.post(url, {"service_account": sa}, format="json", **key("t1"))
    assert first.status_code == 201 and again.json() == first.json()
    assert User.objects.get(pk=sa).api_tokens.count() == 1


def test_the_host_enrollment_token_is_minted_once(admin):
    api = api_as(admin)
    host = api.post("/api/v1/models/agents.host/", {"name": "h"}, format="json").json()["id"]
    url = f"/api/v1/models/agents.host/{host}/actions/enrollment-tokens"
    first = api.post(url, {}, format="json", **key("e1"))
    again = api.post(url, {}, format="json", **key("e1"))
    assert first.status_code == 201 and again.json() == first.json()
    assert Host.objects.get(pk=host).tokens.count() == 1


def test_a_resource_is_accepted_once():
    ctx = Ctx()
    url = f"/api/v1/models/discovery.resource/{res('runtime', 'odoo19.service').pk}/actions/accept"
    first = ctx.admin_api.post(url, {}, format="json", **key("a1"))
    again = ctx.admin_api.post(url, {}, format="json", **key("a1"))
    assert first.status_code == 200
    assert (again.status_code, again.json()) == (200, first.json())
    assert again["Idempotent-Replayed"] == "true"


def test_prune_removes_only_old_keys(admin, acme):
    url, body, _, _ = routes(admin, acme)["client"]
    api = api_as(admin)
    api.post(url, body, format="json", **key("old"))
    api.post(url, {"name": "B", "slug": "b"}, format="json", **key("new"))
    IdempotencyRecord.objects.filter(key="old").update(
        created_at=timezone.now() - idempotency.RETENTION - timedelta(minutes=1)
    )
    assert idempotency.prune() == 1
    assert list(IdempotencyRecord.objects.values_list("key", flat=True)) == ["new"]


def test_an_expired_key_is_dropped_on_the_next_keyed_request_without_prune(admin, acme):
    url, body, _, _ = routes(admin, acme)["client"]
    api = api_as(admin)
    api.post(url, body, format="json", **key("old"))
    IdempotencyRecord.objects.filter(key="old").update(
        created_at=timezone.now() - idempotency.RETENTION - timedelta(minutes=1)
    )
    # A new request with the old key is a new request, not a replay or a 409.
    again = api.post(url, {"name": "C", "slug": "c"}, format="json", **key("old"))
    assert again.status_code == 201 and "Idempotent-Replayed" not in again
    assert IdempotencyRecord.objects.filter(key="old").count() == 1


def test_an_approval_is_recorded_once_and_replays(world):
    from base.tests.operations_helpers import client_target
    from fleet.operations.models import Approval
    from fleet.tests.operations_helpers import create

    admin = make_admin()
    op = create(admin, [client_target(world.a)], "k")
    url = f"/api/v1/models/operations.operation/{op.pk}/actions/approve"
    api = api_as(admin)
    first = api.post(url, {"plan_revision": 1}, format="json", **key("ap1"))
    again = api.post(url, {"plan_revision": 1}, format="json", **key("ap1"))
    assert first.status_code == 200
    assert (again.status_code, again.json()) == (200, first.json())
    assert Approval.objects.count() == 1
    assert api.post(url, {"plan_revision": 2}, format="json", **key("ap1")).status_code == 409
