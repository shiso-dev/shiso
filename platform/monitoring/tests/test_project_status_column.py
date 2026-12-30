"""The list of projects says how each project is, in the words of its card."""

import csv
from types import SimpleNamespace
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from base.tenancy.models import Environment, Project
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin

from .alerts_helpers import make_incident
from .test_environment_status import monitored
from .test_incident_scope import person

pytestmark = pytest.mark.django_db
PROJECTS = "/api/v1/models/tenancy.project/"


def listed(user: Any) -> dict[str, tuple[str, str | None]]:
    response = api_as(user).get(f"{PROJECTS}?page_size=100")
    assert response.status_code == 200, response.content
    return {
        row["name"]: (row["environment_health"], (row["environment_health_look"] or {}).get("tone"))
        for row in response.json()["results"]
    }


def columns(user: Any) -> dict[str, dict[str, Any]]:
    response = api_as(user).get("/api/v1/views/projects")
    assert response.status_code == 200, response.content
    return {node["field"]: node for node in response.json()["list"]["children"]}


def test_the_list_has_a_status_column_in_the_cards_words(world: SimpleNamespace) -> None:
    status = columns(make_admin("boss"))["environment_health"]
    assert (status["label"], status["widget"]) == ("Status", "status")
    assert not status.get("ordering")
    for words in ("All healthy", "with a problem", "not monitored", "not known yet", "Empty:"):
        assert words in status.get("help", ""), words


def test_each_person_reads_only_what_the_card_would_show(world: SimpleNamespace) -> None:
    make_incident(environment=world.envs["A1-prod"], severity="critical")
    monitored(world.envs["B1-stg"], {"state": 1, "http_status": 200})

    boss = listed(make_admin("boss"))
    assert boss["A1"] == ("1 with a problem", "danger")
    assert set(boss) == {"A1", "A2", "B1"}

    client = listed(person("client-b", client=world.b))
    assert client == {"B1": boss["B1"]} == {"B1": ("1 not monitored", "neutral")}

    # the incident is on an environment this person does not see
    one = person("env-a1", environment=world.envs["A1-stg"])
    assert listed(one) == {"A1": ("1 not monitored", "neutral")}
    assert "environment_health" in columns(one)


def test_the_list_takes_no_query_for_each_project(world: SimpleNamespace) -> None:
    client = api_as(make_admin("boss"))

    def queries() -> int:
        with CaptureQueriesContext(connection) as caught:
            assert client.get(f"{PROJECTS}?page_size=100").status_code == 200
        return len(caught.captured_queries)

    monitored(world.envs["A1-prod"], {"state": 1, "http_status": 200})
    make_incident(environment=world.envs["A1-stg"], severity="warning")
    queries()  # what is read once for the process is read
    few = queries()
    for n in range(5):  # each with environments of the same two kinds, so the same work is done
        project = Project.objects.create(client=world.a, name=f"More {n}")
        seen, broken = (
            Environment.objects.create(
                project=project, client=world.a, name=f"More {n} {kind}", kind=kind
            )
            for kind in ("production", "staging")
        )
        monitored(seen, {"state": 1, "http_status": 200})
        make_incident(environment=broken, severity="warning", subject=f"down {n}")
    assert queries() == few


def test_the_export_holds_the_column(world: SimpleNamespace) -> None:
    make_incident(environment=world.envs["A1-prod"], severity="critical")
    export: Any = api_as(make_admin("boss")).get("/api/v1/exports/tenancy.Project")
    rows = csv.DictReader(b"".join(export.streaming_content).decode("utf-8-sig").splitlines())
    assert {row["Status"] for row in rows} >= {"1 with a problem"}
