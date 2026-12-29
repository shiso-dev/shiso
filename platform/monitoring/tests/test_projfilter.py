"""The list of projects stands by name, and "With open incidents" finds by what the person may
read."""

from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast

import pytest
from django.db import connection
from django.db.models import Q
from django.test.utils import CaptureQueriesContext

from base.tenancy.models import Environment, Project
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.view_engine.domains import to_q
from fleet.tests.agents_helpers import make_host

from .alerts_helpers import make_incident
from .test_envlists import PROJECTS
from .test_envlists import deaf as deaf  # noqa: F401
from .test_incident_scope import person

pytestmark = pytest.mark.django_db


def pages(user: Any, query: str, link: str = "next") -> list[tuple[str, str]]:
    url: str | None = f"{PROJECTS}?{query}"
    found: list[tuple[str, str]] = []
    client = api_as(user)
    while url:
        response = client.get(url)
        assert response.status_code == 200, response.content
        body = response.json()
        rows = [(row["name"], row["client_name"]) for row in body["results"]]
        found = found + rows if link == "next" else rows + found
        url = body[link]
    return found


@pytest.fixture
def named(world: SimpleNamespace) -> SimpleNamespace:
    """Made in another order than they should stand, one name under two clients."""
    Environment.objects.all().delete()
    Project.objects.all().delete()
    for client, name in ((world.b, "same"), (world.a, "zulu"), (world.a, "same"), (world.b, "alf")):
        Project.objects.create(client=client, name=name)
    return world


def test_projects_stand_by_name_then_age_over_pages_of_one(named: SimpleNamespace) -> None:
    a, b = named.a.name, named.b.name
    by_name = [("alf", b), ("same", b), ("same", a), ("zulu", a)]
    boss = make_admin("boss")
    assert pages(boss, "page_size=100") == by_name
    assert pages(boss, "page_size=1") == by_name
    last = api_as(boss).get(f"{PROJECTS}?page_size=1").json()
    while last["next"]:
        url = last["next"]
        last = api_as(boss).get(url).json()
    query = url.split("?", 1)[1]
    assert pages(boss, query, "previous") == by_name


def test_a_named_order_still_wins(named: SimpleNamespace) -> None:
    boss = make_admin("boss")
    assert [n for n, _ in pages(boss, "ordering=-name")] == ["zulu", "same", "same", "alf"]
    assert [n for n, _ in pages(boss, "ordering=id")] == ["same", "zulu", "same", "alf"]


def rows(user: Any, query: str = "filter=open_incidents") -> dict[str, int | None]:
    response = api_as(user).get(f"{PROJECTS}?page_size=100&{query}")
    assert response.status_code == 200, response.content
    return {row["name"]: row["open_incidents"] for row in response.json()["results"]}


def filter_keys(user: Any) -> set[str]:
    body = api_as(user).get("/api/v1/views/tenancy.Project").json()
    return {node["key"] for node in body["filters"]["children"]}


def test_projects_with_open_and_acknowledged_incidents(world: SimpleNamespace) -> None:
    make_incident(environment=world.envs["A1-stg"])
    make_incident(environment=world.envs["A1-prod"], state="acknowledged")
    make_incident(environment=world.envs["A2-stg"], state="recovered")
    boss = make_admin("boss")
    assert rows(boss) == {"A1": 2}
    assert rows(boss, "")["A2"] is None
    assert "open_incidents" in filter_keys(boss)
    export: Any = api_as(boss).get("/api/v1/exports/tenancy.Project?filter=open_incidents")
    assert len(b"".join(export.streaming_content).splitlines()) == 2


def test_a_servers_incident_finds_no_project_and_empties_nothing(world: SimpleNamespace) -> None:
    make_incident(environment=world.envs["A1-stg"])
    make_incident(host=make_host())
    boss = make_admin("boss")
    assert rows(boss) == {"A1": 1}
    request: Any = SimpleNamespace(user=boss)
    fields = {"open_incidents": lambda: cast(Any, Project).with_open_incidents(request)}
    without = Project.objects.filter(to_q([["open_incidents", "=", False]], fields))
    assert without.count() == Project.objects.count() - 1
    assert Project.objects.filter(cast(Q, fields["open_incidents"]())).count() == 1


def test_another_environments_incident_does_not_show_the_project(world: SimpleNamespace) -> None:
    make_incident(environment=world.envs["A1-prod"])
    one = person("env-a1", environment=world.envs["A1-stg"])
    assert rows(one) == {}
    assert rows(one, "") == {"A1": None}
    assert rows(person("client-b", client=world.b)) == {}


def test_nothing_is_found_for_who_may_not_read_incidents(
    world: SimpleNamespace, deaf: None
) -> None:
    make_incident(environment=world.envs["A1-stg"])
    assert rows(person("client-a", client=world.a)) == {}


def test_the_filter_is_not_there_without_the_group_of_its_field(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    computed = cast(Any, Project)._computed
    closed = replace(computed["open_incidents"], groups="administrator")
    monkeypatch.setitem(computed, "open_incidents", closed)
    one = person("client-a", client=world.a)
    assert "open_incidents" not in filter_keys(one)
    export = "/api/v1/exports/tenancy.Project?"
    for url in (f"{PROJECTS}?", f"{PROJECTS}?group_by=client&", export):
        assert api_as(one).get(f"{url}filter=open_incidents").status_code == 400, url


@pytest.mark.parametrize("query", ["", "&filter=open_incidents"])
def test_as_many_queries_for_30_projects_as_for_3(world: SimpleNamespace, query: str) -> None:
    admin = make_admin("boss")

    def add(n: int) -> None:
        project = Project.objects.create(client=world.a, name=f"p{n}")
        env = Environment.objects.create(
            project=project, client=world.a, name=f"s{n}", kind="staging"
        )
        make_incident(environment=env)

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
