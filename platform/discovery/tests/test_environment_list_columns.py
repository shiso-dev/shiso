"""The counters that lead to the environments, and the list's further columns."""

from types import SimpleNamespace
from typing import Any

import pytest

from base.accounts.models import ColumnPreference, Grant, Role
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from discovery import visibility
from discovery.models import Resource
from fleet.tests.agents_helpers import make_host

from .discovery_access_helpers import seed_resource

pytestmark = pytest.mark.django_db
LIST = "/api/v1/models/tenancy.environment/"


def views(user: Any, model: str) -> dict[str, Any]:
    body: dict[str, Any] = api_as(user).get(f"/api/v1/views/{model}").json()
    return body


def smart_buttons(body: dict[str, Any]) -> list[str]:
    return [c["action"] for c in body["form"]["children"] if c["type"] == "smartbutton"]


def test_the_counter_of_environments_is_on_the_client_and_no_longer_on_the_project() -> None:
    admin = make_admin()
    assert "project.environments" not in smart_buttons(views(admin, "tenancy.Project"))
    client = views(admin, "tenancy.Client")
    assert "client.environments" in smart_buttons(client)
    actions = {a["key"]: a for a in client["actions"]}
    assert actions["client.environments"]["route"] == "/environments"
    assert actions["client.environments"]["parameters"] == {"client": "$id"}


def test_the_list_has_the_odoo_version_and_an_optional_client_email() -> None:
    body = views(make_admin(), "tenancy.Environment")
    columns = {c["field"]: c for c in body["list"]["children"]}
    assert columns["odoo_version"]["label"] == "Odoo version"
    assert columns["client_email"]["label"] == "Client email"
    assert columns["client_email"]["optional"] is True
    # "Last checked" is switched on in the list's column menu; Status says what it was read for
    assert columns["observation"]["optional"] is True
    assert not columns["odoo_version"].get("optional")


def service(env: Any, name: str, version: str) -> None:
    resource = seed_resource(make_host(), name, env)
    resource.attributes = {"version": {"value": version}}
    resource.save(update_fields=["attributes"])


def versions(user: Any) -> dict[str, str]:
    response = api_as(user).get(f"{LIST}?page_size=100")
    return {row["name"]: row["odoo_version"] for row in response.json()["results"]}


def test_the_version_of_each_service_of_an_environment(world: SimpleNamespace) -> None:
    service(world.envs["A1-stg"], "one", "19.0")
    service(world.envs["A1-stg"], "two", "18.0")
    service(world.envs["A2-stg"], "three", "19.0")
    service(world.envs["A2-stg"], "four", "19.0")
    found = versions(make_admin())
    assert found["A1-stg"] == "18.0, 19.0" and found["A2-stg"] == "19.0"
    assert found["A1-prod"] == ""


def test_a_version_shows_only_where_the_person_may_see_the_service(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    service(world.envs["A1-stg"], "one", "19.0")
    monkeypatch.setattr(visibility, "visible_resources", lambda ctx: Resource.objects.none())
    assert versions(make_admin())["A1-stg"] == ""


def test_the_client_email_shows_to_whoever_sees_the_environment_and_no_one_else(
    world: SimpleNamespace,
) -> None:
    world.a.email, world.b.email = "it@a.test", "it@b.test"
    world.a.save()
    world.b.save()
    user = make_user("one-environment")
    Grant.objects.create(
        user=user, role=Role.objects.get(key="developer"), environment=world.envs["A1-stg"]
    )
    rows = api_as(user).get(f"{LIST}?page_size=100").json()["results"]
    assert [row["client_email"] for row in rows] == ["it@a.test"]
    # chosen as a column, it is in that person's export, with no other client's
    ColumnPreference.objects.create(
        user=user, view_key="environments.list", columns=["name", "client_email"]
    )
    export: Any = api_as(user).get("/api/v1/exports/tenancy.Environment")
    text = b"".join(export.streaming_content).decode()
    assert "Client email" in text and "it@a.test" in text and "b.test" not in text
    # the client's own page shows that person the same
    assert api_as(user).get(f"/api/v1/models/tenancy.client/{world.a.pk}").json()["email"]
