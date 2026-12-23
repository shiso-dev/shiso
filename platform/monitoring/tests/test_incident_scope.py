# ruff: noqa: E501
"""M06-3 (g) and (h), decisions 0161 and 0164, owner choices section G "Scope leaks": incidents
follow client and project scope (tests with two clients, as in A48), the Incidents list is read
only with one action, and the menu shows only for a person who may open it."""

from types import SimpleNamespace
from typing import Any

import pytest
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from base.accounts.models import Grant, Role, User
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.view_engine import menu
from base.view_engine.registry import declarations
from fleet.tests.agents_helpers import make_host

from .alerts_helpers import make_incident

pytestmark = pytest.mark.django_db
LIST = "/api/v1/models/monitoring.incident/"


def person(name: str, role: str = "functional_consultant", **scope: Any) -> User:
    user = make_user(name)
    Grant.objects.create(user=user, role=Role.objects.get(key=role), **scope)
    return user


def seen(user: User) -> set[str]:
    response = api_as(user).get(LIST + "?page_size=100")
    assert response.status_code == 200, response.content
    return {row["subject"] for row in response.json()["results"]}


def world_of_incidents(world: SimpleNamespace) -> dict[str, Any]:
    return {
        "a1": make_incident(environment=world.envs["A1-stg"], subject="A1 stg down"),
        "a2": make_incident(environment=world.envs["A2-stg"], subject="A2 stg down"),
        "b": make_incident(environment=world.envs["B1-stg"], subject="B1 stg down"),
        "host": make_incident(
            host=make_host(), event_type="agent_offline", subject="Server offline"
        ),
        "platform": make_incident(event_type="database_size_high", subject="Database large"),
    }


def test_two_clients_never_see_each_others_incidents(world):
    world_of_incidents(world)
    assert seen(person("client-a", client=world.a)) == {"A1 stg down", "A2 stg down"}
    assert seen(person("client-b", client=world.b)) == {"B1 stg down"}


def test_a_project_or_environment_grant_shows_only_its_own(world):
    world_of_incidents(world)
    assert seen(person("project-a2", project=world.a2)) == {"A2 stg down"}
    assert seen(person("env-a1", environment=world.envs["A1-stg"])) == {"A1 stg down"}


def test_a_server_or_platform_incident_is_for_administrators_only(world):
    world_of_incidents(world)
    assert seen(make_admin("boss")) == {
        "A1 stg down", "A2 stg down", "B1 stg down", "Server offline", "Database large",
    }  # fmt: skip
    assert not {"Server offline", "Database large"} & seen(person("client-a", client=world.a))


def test_another_clients_incident_is_not_found_not_forbidden(world):
    found = world_of_incidents(world)
    api = api_as(person("client-a", client=world.a))
    assert api.get(f"{LIST}{found['a1'].pk}").status_code == 200
    denied = api.get(f"{LIST}{found['b'].pk}")
    assert denied.status_code == 404 and b"B1 stg" not in denied.content


def test_a_person_with_no_grant_sees_nothing(world):
    world_of_incidents(world)
    response = api_as(make_user("nobody")).get(LIST)
    assert response.status_code in (403, 404) or response.json()["results"] == []


def test_the_list_is_read_only_apart_from_acknowledge_for_everyone(world):
    found = world_of_incidents(world)
    api = api_as(make_admin("boss"))
    one = f"{LIST}{found['a1'].pk}"
    assert api.post(LIST, {"subject": "x"}, format="json").status_code in (403, 405)
    assert api.patch(one, {"count": 99}, format="json").status_code in (403, 405)
    assert api.delete(one).status_code in (403, 405)
    found["a1"].refresh_from_db()
    assert found["a1"].count == 3
    declared = declarations()["monitoring.Incident"]
    assert "acknowledge" in declared.verbs and not {"edit", "delete"} & set(declared.verbs)


def test_a_person_who_sees_an_incident_but_does_not_receive_alerts_cannot_acknowledge_it(world):
    """Owner question 2 (recommendation): whoever holds `receive_alerts` for the scope may."""
    found = world_of_incidents(world)
    consultant, ops = (
        person("consultant-a", client=world.a),
        person("ops-a", "operations", client=world.a),
    )
    one = f"{LIST}{found['a1'].pk}"
    assert api_as(consultant).get(one).json()["actions"]["acknowledge"]["allowed"] is False
    assert api_as(ops).get(one).json()["actions"]["acknowledge"]["allowed"] is True
    body = {"note": "On it"}
    assert (
        api_as(consultant).post(f"{one}/actions/acknowledge", body, format="json").status_code
        == 403
    )
    assert api_as(person("ops-b", "operations", client=world.b)).post(
        f"{one}/actions/acknowledge", body, format="json"
    ).status_code in (403, 404)
    assert api_as(ops).post(f"{one}/actions/acknowledge", body, format="json").status_code in (
        200,
        204,
    )


def test_the_incidents_screen_is_declared_with_filters_and_group_by(world):
    declared = declarations()["monitoring.Incident"]
    assert declared.route == "/incidents"
    names = (
        {g.key for g in declared.list.group_by}
        | set(declared.list.search)
        | {f.key for f in declared.filters.children}
    )
    for word in ("state", "severity", "event", "environment", "project", "client"):
        assert any(word in name for name in names), (word, sorted(names))


# ---- (h) the menu ----


def shown(user: User) -> list[str]:
    request = Request(APIRequestFactory().get("/"))
    request.user = user
    apps = {app["key"]: app for app in menu.navigation_for(request)["apps"]}
    return [item["route"] for item in apps.get("monitoring.menu_monitoring", {}).get("items", [])]


def test_incidents_shows_under_monitoring_only_for_a_person_who_may_open_the_list(world):
    # the alert setup beside it (M06-5) is for administrators only
    assert shown(make_admin("boss")) == [
        "/incidents",
        "/delivery-log",
        "/alert-rules",
        "/channels",
        "/alert-recipients",
        "/maintenance-windows",
    ]
    assert shown(person("client-a", client=world.a)) == ["/incidents"]
    assert shown(make_user("nobody")) == []  # no grant: the Monitoring menu is not shown at all
    request = Request(APIRequestFactory().get("/"))
    request.user = make_user("nobody-two")
    assert "monitoring.menu_monitoring" not in [
        a["key"] for a in menu.navigation_for(request)["apps"]
    ]
