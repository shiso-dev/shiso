"""The filter "With a problem" of projects finds exactly the cards that say "N with a problem"."""

import json
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast
from urllib.parse import quote

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from base.accounts.models import Grant, Role, RoleCapability
from base.tenancy.models import Environment, Project
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.tests.test_service_accounts import bearer, make_sa

from .alerts_helpers import make_incident
from .test_environment_alert import fill_disk
from .test_environment_status import monitored
from .test_envlists import PROJECTS
from .test_incident_scope import person

pytestmark = pytest.mark.django_db
UP = {"state": 1, "http_status": 200}
QUERY = "filter=environment_problems"


def listed(user: Any, query: str = "") -> dict[str, str]:
    response = api_as(user).get(f"{PROJECTS}?page_size=100&{query}")
    assert response.status_code == 200, response.content
    return {row["name"]: row["environment_health"] for row in response.json()["results"]}


def said_wrong(user: Any) -> set[str]:
    return {name for name, word in listed(user).items() if "with a problem" in word}


def filter_keys(user: Any) -> list[str]:
    body = api_as(user).get("/api/v1/views/tenancy.Project").json()
    return [node["key"] for node in body["filters"]["children"]]


@pytest.fixture
def projects(world: SimpleNamespace) -> SimpleNamespace:
    Environment.objects.all().delete()
    Project.objects.all().delete()
    envs = {}
    for name in ("incident", "offline", "disk", "warning", "unmonitored", "healthy", "empty"):
        project = Project.objects.create(client=world.a, name=name)
        if name != "empty":
            envs[name] = Environment.objects.create(
                project=project, client=world.a, name=name, kind="staging"
            )
    make_incident(environment=envs["incident"])
    monitored(envs["offline"], UP, heartbeat=timedelta(hours=1))
    monitored(envs["disk"], UP)
    fill_disk(envs["disk"], 96)
    make_incident(environment=envs["warning"], severity="info")
    monitored(envs["healthy"], UP)
    return world


@pytest.mark.parametrize("role", ["administrator", "functional_consultant", "developer"])
def test_the_filter_finds_the_cards_that_say_a_problem(
    projects: SimpleNamespace, role: str
) -> None:
    user = (
        make_admin("boss")
        if role == "administrator"
        else person("one", role=role, client=projects.a)
    )
    wrong = {"incident", "offline", "disk", "warning"}
    assert said_wrong(user) == wrong
    assert set(listed(user, QUERY)) == wrong
    assert filter_keys(user)[-2:] == ["open_incidents", "environment_problems"]
    export: Any = api_as(user).get(f"/api/v1/exports/tenancy.Project?{QUERY}")
    assert len(b"".join(export.streaming_content).splitlines()) == len(wrong) + 1
    grouped = api_as(user).get(f"{PROJECTS}?group_by=client&{QUERY}")
    assert grouped.status_code == 200, grouped.content
    assert [group["count"] for group in grouped.json()["groups"]] == [len(wrong)]


def test_a_neighbours_problem_does_not_find_the_project(world: SimpleNamespace) -> None:
    make_incident(environment=world.envs["A1-prod"])
    one = person("env-a1", environment=world.envs["A1-stg"])
    assert said_wrong(one) == set()
    assert listed(one, QUERY) == {}
    assert listed(person("client-b", client=world.b), QUERY) == {}


def test_without_the_group_of_its_field_there_is_no_filter(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    computed = cast(Any, Project)._computed
    closed = replace(computed["environment_problems"], groups="administrator")
    monkeypatch.setitem(computed, "environment_problems", closed)
    one = person("client-a", client=world.a)
    assert "environment_problems" not in filter_keys(one)
    export = "/api/v1/exports/tenancy.Project?"
    for url in (f"{PROJECTS}?", f"{PROJECTS}?group_by=client&", export):
        assert api_as(one).get(f"{url}{QUERY}").status_code == 400, url


@pytest.mark.parametrize("query", ["", f"&{QUERY}"])
def test_as_many_queries_for_30_projects_as_for_3(world: SimpleNamespace, query: str) -> None:
    admin = make_admin("boss")

    def add(n: int) -> None:
        project = Project.objects.create(client=world.a, name=f"p{n}")
        env = Environment.objects.create(
            project=project, client=world.a, name=f"s{n}", kind="staging"
        )
        monitored(env, UP, heartbeat=timedelta(hours=1))

    def queries() -> int:
        client = api_as(admin)
        url = f"{PROJECTS}?page_size=100{query}"
        client.get(url)  # what only the first request reads
        with CaptureQueriesContext(connection) as found:
            assert client.get(url).status_code == 200
        return len(found.captured_queries)

    Environment.objects.all().delete()
    Project.objects.all().delete()
    for n in range(3):
        add(n)
    three = queries()
    for n in range(3, 30):
        add(n)
    assert queries() == three


def test_grants_for_two_clients_of_which_one_only_adopts(world: SimpleNamespace) -> None:
    for name in ("A1-stg", "B1-stg"):
        make_incident(environment=world.envs[name])
    user = make_user("two")
    for capability, client in (("view_inventory", world.a), ("adopt_inventory", world.b)):
        role = Role.objects.create(key=capability, name=capability)
        RoleCapability.objects.create(role=role, capability=capability, level="all")
        Grant.objects.create(user=user, role=role, client=client)
    assert set(listed(user)) == {"A1", "A2"}  # adopting alone lists no project of B
    assert set(listed(user, QUERY)) == said_wrong(user) == {"A1"}


def test_an_api_token_finds_what_its_own_grants_show(world: SimpleNamespace) -> None:
    for name in ("A1-stg", "B1-stg"):
        make_incident(environment=world.envs[name])
    owner = make_user("owner")  # sees both clients; the token sees A
    for client in (world.a, world.b):
        Grant.objects.create(user=owner, role=Role.objects.get(key="developer"), client=client)
    api = bearer(make_sa(make_admin("boss"), owner, world.a)[1])
    cards = api.get(f"{PROJECTS}?page_size=100").json()["results"]
    found = api.get(f"{PROJECTS}?page_size=100&{QUERY}")
    assert found.status_code == 200, found.content
    assert {row["name"] for row in cards} == {"A1", "A2"}
    assert [row["name"] for row in found.json()["results"]] == ["A1"]


@pytest.mark.parametrize(
    "query",
    [
        "domain=" + quote(json.dumps([["environment_problems", "!=", False]])),
        "ordering=environment_problems",
        "ordering=-environment_problems",
    ],
)
def test_the_field_typed_into_the_address_is_refused(world: SimpleNamespace, query: str) -> None:
    make_incident(environment=world.envs["B1-stg"])
    response = api_as(make_admin("boss")).get(f"{PROJECTS}?{query}")
    assert response.status_code == 400, response.content


def test_a_neighbours_offline_server_does_not_find_the_project(world: SimpleNamespace) -> None:
    monitored(world.envs["A1-prod"], UP, heartbeat=timedelta(hours=1))
    assert set(listed(make_admin("boss"), QUERY)) == {"A1"}
    one = person("env-a1", environment=world.envs["A1-stg"])
    assert said_wrong(one) == set()
    assert listed(one, QUERY) == {}


def test_as_many_queries_with_server_samples(world: SimpleNamespace) -> None:
    admin = make_admin("boss")
    Environment.objects.all().delete()
    Project.objects.all().delete()

    def add(n: int) -> None:
        project = Project.objects.create(client=world.a, name=f"p{n}")
        env = Environment.objects.create(
            project=project, client=world.a, name=f"s{n}", kind="staging"
        )
        monitored(env, UP)
        fill_disk(env, 96)

    def queries(wrong: int) -> int:
        client = api_as(admin)
        url = f"{PROJECTS}?page_size=100&{QUERY}"
        client.get(url)  # what only the first request reads
        with CaptureQueriesContext(connection) as found:
            response = client.get(url)
        assert response.json()["count"] == wrong  # the server's disk was read
        return len(found.captured_queries)

    for n in range(3):
        add(n)
    three = queries(3)
    for n in range(3, 30):
        add(n)
    assert queries(30) == three
