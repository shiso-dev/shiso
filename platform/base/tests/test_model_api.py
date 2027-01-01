"""The generic model API: one engine enforces scope, writes, actions and denial audit (0153)."""

from uuid import uuid4

import pytest
from django.test import override_settings
from rest_framework.test import APIClient

from base.accounts.models import Grant, RoleCapability, User
from base.audit.models import AuditEvent
from base.tenancy.models import Client, Project

from .authority_helpers import api_as as plain_api_as
from .authority_helpers import users as users  # noqa: F401
from .authority_helpers import world as world  # noqa: F401
from .invitations_grants_helpers import make_user

pytestmark = pytest.mark.django_db

GENERIC = {
    "clients": "/api/v1/models/tenancy.client/",
    "projects": "/api/v1/models/tenancy.project/",
    "environments": "/api/v1/models/tenancy.environment/",
}
PROJECT = "/api/v1/models/tenancy.project"
with_actions = override_settings(ROOT_URLCONF="base.tests.model_api_urls")
append_only = override_settings(ROOT_URLCONF="base.tests.model_api_urls_append_only")


def api_as(user: User) -> APIClient:
    api = plain_api_as(user)
    api.default_format = "json"
    return api


def denied() -> int:
    return AuditEvent.objects.filter(action="api.denied", outcome="denied").count()


def test_a_scoped_person_lists_only_their_records_and_gets_404_for_others(users, world):
    api = api_as(users["client_a"])
    listed = {row["name"] for row in api.get(GENERIC["projects"]).json()["results"]}
    assert listed == {"A1", "A2"}
    assert api.get(f"{PROJECT}/{world.b1.pk}").status_code == 404
    assert api.get(f"/api/v1/models/tenancy.client/{world.a.pk}").status_code == 200


def test_writes_outside_scope_are_404_and_inside_scope_without_the_level_are_403(users, world):
    api = api_as(users["client_a"])
    assert api.patch(f"{PROJECT}/{world.b1.pk}", {"name": "x"}).status_code == 404
    assert api.delete(f"{PROJECT}/{world.b1.pk}").status_code == 404
    before = denied()
    assert api.patch(f"{PROJECT}/{world.a1.pk}", {"name": "x"}).status_code == 403
    assert api.delete(f"{PROJECT}/{world.a1.pk}").status_code == 403
    new = {"name": "x", "client": world.a.pk}
    adds = RoleCapability.objects.filter(role__key="developer", capability="add_clients")
    adds.update(level="none")
    assert api.post(GENERIC["projects"], new).status_code == 403
    assert denied() == before + 3
    # with "Add clients and projects" (a developer's default) the same person adds one there
    adds.update(level="all")
    assert api.post(GENERIC["projects"], new).status_code == 201
    assert api.post(GENERIC["projects"], {**new, "client": world.b.pk}).status_code == 400


@pytest.mark.parametrize("key", [None, "k-1"])
def test_a_denied_write_leaves_exactly_one_audit_row_with_or_without_a_key(users, world, key):
    headers = {"HTTP_IDEMPOTENCY_KEY": key} if key else {}
    before = denied()
    response = api_as(users["client_a"]).patch(
        f"{PROJECT}/{world.a1.pk}", {"name": "x"}, format="json", **headers
    )
    assert response.status_code == 403
    assert denied() == before + 1


def test_a_write_by_an_administrator_with_a_key_works_and_replays(users, world):
    api = api_as(users["admin"])
    url = f"{PROJECT}/{world.a1.pk}"
    first = api.patch(url, {"name": "renamed"}, format="json", HTTP_IDEMPOTENCY_KEY="p1")
    again = api.patch(url, {"name": "renamed"}, format="json", HTTP_IDEMPOTENCY_KEY="p1")
    assert (first.status_code, again.status_code) == (200, 200)
    assert again["Idempotent-Replayed"] == "true"
    # B1 still has environments: a refusal with a reason, not a 500
    assert api.delete(f"{PROJECT}/{world.b1.pk}", HTTP_IDEMPOTENCY_KEY="d1").status_code == 409


def test_a_delete_with_a_key_returns_204_and_removes_the_row(users, world):
    api = api_as(users["admin"])
    project = Project.objects.create(client=world.a, name="Empty")
    assert api.delete(f"{PROJECT}/{project.pk}", HTTP_IDEMPOTENCY_KEY="del-1").status_code == 204
    assert not Project.objects.filter(pk=project.pk).exists()


@pytest.mark.parametrize("field", ["id", "client_name", "environment_count", "actions", "nonsense"])
def test_a_field_that_is_read_only_or_undeclared_is_a_400(users, world, field):
    api = api_as(users["admin"])
    response = api.patch(f"{PROJECT}/{world.a1.pk}", {"name": "ok", field: "x"}, format="json")
    assert response.status_code == 400 and field in response.json()
    assert Project.objects.get(pk=world.a1.pk).name == "A1"
    created = api.post(GENERIC["projects"], {"name": "n", "client": world.a.pk, field: "x"})
    assert created.status_code == 400 and field in created.json()


def test_scope_and_role_checks_come_before_the_field_check(users, world):
    api = api_as(users["client_a"])
    body = {"name": "x", "nonsense": 1}
    assert api.patch(f"{PROJECT}/{world.b1.pk}", body).status_code == 404
    assert api.patch(f"{PROJECT}/{world.a1.pk}", body).status_code == 403


def test_the_client_people_lines_are_still_writable_through_the_generic_route(users):
    api = api_as(users["admin"])
    body = {"name": "Zed", "slug": "zed", "contacts": [{"name": "P", "email": "p@x.test"}]}
    created = api.post(GENERIC["clients"], body, format="json")
    assert created.status_code == 201, created.content
    assert Client.objects.get(slug="zed").contacts.count() == 1


def test_only_declared_models_are_reachable(users):
    api = api_as(users["admin"])
    assert api.get("/api/v1/models/accounts.personcapability/").status_code == 404


def test_authority_is_checked_live_on_every_request(users, world):
    api = api_as(users["client_a"])
    url = f"{PROJECT}/{world.a1.pk}"
    assert api.get(url).status_code == 200
    Grant.objects.filter(user=users["client_a"]).delete()
    # without any access the list is closed: the same answer for a record that is there or not
    refused = [api.get(u) for u in (url, f"{PROJECT}/999999999")]
    assert [r.status_code for r in refused] == [403, 403]
    assert refused[0].json() == refused[1].json()


@with_actions
def test_an_undeclared_action_is_404_and_a_declared_one_runs_through_the_checks(users, world):
    api = api_as(users["admin"])
    base = f"{PROJECT}/{world.a1.pk}/actions"
    assert api.post(f"{base}/delete_everything", {}).status_code == 404
    assert api.post(f"{base}/sweep", {}).status_code == 404  # a list action is not a record action
    assert api.post(f"{PROJECT}/actions/rename", {}).status_code == 404
    assert api.post(f"{base}/rename", {"name": "locked"}, format="json").status_code == 200
    refused = api.post(f"{base}/rename", {"name": "again"}, format="json")
    assert refused.status_code == 409 and "Locked" in refused.json()["detail"]
    assert Project.objects.get(pk=world.a1.pk).name == "locked"
    assert api.post(f"{PROJECT}/actions/sweep", {}).json() == {"swept": True}


@with_actions
def test_an_action_is_404_outside_scope_403_without_the_level_and_400_on_bad_fields(users, world):
    dev = api_as(users["client_a"])
    out = f"{PROJECT}/{world.b1.pk}/actions/rename"
    inside = f"{PROJECT}/{world.a1.pk}/actions/rename"
    before = denied()
    assert dev.post(out, {"name": "x"}).status_code == 404
    assert dev.post(inside, {"name": "x"}, HTTP_IDEMPOTENCY_KEY="a1").status_code == 403
    assert denied() == before + 1
    admin = api_as(users["admin"])
    assert admin.post(inside, {"name": "x", "id": 5}, format="json").status_code == 400
    assert admin.post(inside, {}, format="json").status_code == 400


@with_actions
def test_an_action_with_a_key_runs_once(users, world):
    api = api_as(users["admin"])
    url = f"{PROJECT}/{world.a1.pk}/actions/rename"
    first = api.post(url, {"name": "once"}, format="json", HTTP_IDEMPOTENCY_KEY="r1")
    again = api.post(url, {"name": "once"}, format="json", HTTP_IDEMPOTENCY_KEY="r1")
    assert first.status_code == 200 and again["Idempotent-Replayed"] == "true"


@append_only
def test_an_append_only_model_refuses_update_and_delete(users, world):
    api = api_as(users["admin"])
    url = f"{PROJECT}/{world.a1.pk}"
    assert api.patch(url, {"name": "x"}, format="json").status_code == 405
    assert api.put(url, {"name": "x", "client": world.a.pk}, format="json").status_code == 405
    assert api.delete(url).status_code == 405
    assert Project.objects.filter(pk=world.a1.pk, name="A1").exists()
    assert api.post(GENERIC["projects"], {"name": "new", "client": world.a.pk}).status_code == 201


def test_export_and_views_use_the_same_scope_rule(users, world):
    api = api_as(users["client_a"])
    export = api.get("/api/v1/exports/tenancy.Project")
    text = b"".join(export.streaming_content).decode()  # type: ignore[attr-defined]
    assert "A1" in text and "B1" not in text
    assert api.get("/api/v1/views/tenancy.Project").status_code == 200
    # by the address of its API too: all that a field that picks a project knows
    named = api.get("/api/v1/views/tenancy.project")
    assert named.status_code == 200 and named.json()["resource"]["endpoint"] == GENERIC["projects"]
    nobody = api_as(make_user("views-nobody"))  # both names, one answer
    answers = [nobody.get(f"/api/v1/views/tenancy.{name}") for name in ("Project", "project")]
    assert answers[0].status_code == answers[1].status_code
    assert answers[0].content == answers[1].content


@with_actions
def test_the_a01_sweep_reaches_declared_and_undeclared_action_routes(users, world):
    from .m02_sweep import discover

    routes, problems = discover()
    assert problems == []
    actions = {
        (r.name, dict(r.fixed_kwargs)["action"]) for r in routes if r.collection == "actions"
    }
    assert {
        ("model-tenancy.project-action", "rename"),
        ("model-tenancy.project-action", "undeclared.action"),
        ("model-tenancy.project-list-action", "sweep"),
    } <= actions
    api = api_as(users["client_a"])
    for route in (r for r in routes if r.collection == "actions"):
        url = route.url(
            {"project": world.b1.pk, "operation": uuid4()}
            | dict.fromkeys(
                (
                    "host",
                    "scan",
                    "resource",
                    "proposal",
                    "incident",
                    "backup",
                    "repository",
                    "alert_rule",
                    "maintenance_window",
                    "alert_mute",
                    "channel",
                    "alert_recipient",
                    "delivery",
                    "deployment",
                    "mail_server",
                    "notification",
                    "backup_destination",
                    "user",
                    "grant",
                    "role",
                    "token",
                    "module",
                    "setting",
                    "client",
                ),
                world.b1.pk,
            )
            | {"service_account": world.b1.pk, "environment": world.envs["B1-prod"].pk}
        )
        # 405: a read; 400: the inbox, where one can only name notifications of one's own
        refused = (
            (400, 404) if url.startswith("/api/v1/models/mail.notification/") else (403, 404, 405)
        )
        assert api.post(url, {"name": "x"}).status_code in refused, url
