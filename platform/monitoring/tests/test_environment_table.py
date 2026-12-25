"""A project's page lists its environments as the list of `/environments` draws them."""

from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from django.utils import timezone
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tests.test_xml_views import addon, build, inherit
from base.view_engine import trimming
from discovery import workspace
from discovery.tests.discovery_access_helpers import seed_resource
from fleet.tests.agents_helpers import make_host

from .alerts_helpers import make_incident
from .test_environment_status import monitored, rows
from .test_incident_scope import person

pytestmark = pytest.mark.django_db


def tab(views: dict[str, Any]) -> dict[str, Any]:
    [notebook_tab] = [c for c in views["form"]["children"] if c["key"] == "environments"]
    field: dict[str, Any]
    [field] = notebook_tab["children"]
    return field


def columns(node: dict[str, Any]) -> list[str]:
    return [c["field"] for c in node["children"]]


def test_the_tab_shows_the_columns_of_the_list_without_those_it_leaves_out(
    world: SimpleNamespace,
) -> None:
    api = api_as(person("client-a", client=world.a))  # whoever sees the project
    views = api.get("/api/v1/views/tenancy.Project").json()
    first = [c for c in views["form"]["children"] if c["type"] == "tab"][0]
    assert first["label"] == "Environments"
    field = tab(views)
    assert columns(field["related"]["list"]) == ["name", "kind", "health_status", "open_incidents"]
    listed = api.get("/api/v1/views/tenancy.Environment").json()["list"]["children"]
    words = {c["field"]: c["label"] for c in listed}
    for column in field["related"]["list"]["children"]:
        assert column["label"] == words[column["field"]]
        assert not column.get("ordering") and not column.get("context")
    assert field["route"] == "/environments" and field["target_filter"] == "project"
    assert field["rank"] == "problem" and field["table"] is True


def test_a_column_that_another_module_adds_to_the_list_stands_in_the_tab_too(
    world: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    added = inherit(
        '<xpath expr="//field[@name=\'kind\']" position="after">'
        '<field name="id" string="Number" widget="number"/></xpath>',
        view="base.tenancy_environment_view_list",
    )
    built = build(addon(tmp_path, "aaa", {"v.xml": added}))  # `base` and the made-up module only
    monkeypatch.setattr(trimming, "declarations", lambda: built.models)
    request = Request(APIRequestFactory().get("/"))
    request.user = make_admin()
    field = tab(trimming.trimmed(built.models["tenancy.Project"], request))
    assert columns(field["related"]["list"]) == ["name", "kind", "id"]  # no status, no incidents


def marks(found: dict[str, Any]) -> dict[str, str | None]:
    return {name: (row["problem"] or {}).get("label") for name, row in found.items()}


def test_one_mark_the_first_that_is_true(world: SimpleNamespace) -> None:
    envs = world.envs
    monitored(envs["A1-prod"], {"state": 0, "http_status": 0})  # not answering
    make_incident(environment=envs["A1-prod"])  # and an incident: the first wins
    monitored(envs["A1-stg"], {"state": 1, "http_status": 500})
    monitored(envs["A2-stg"], {"state": 1, "http_status": 200}, heartbeat=timedelta(hours=2))
    monitored(envs["B1-prod"], {"state": 1, "http_status": 200})
    old = seed_resource(make_host(), "old", envs["B1-stg"])  # last checked long ago, unmonitored
    old.last_seen = timezone.now() - timedelta(days=30)
    old.save(update_fields=["last_seen"])
    found = rows(make_admin())
    assert marks(found) == {
        "A1-prod": "Open incident",
        "A1-stg": "Odoo hung: running, but not answering",
        "A2-stg": "Server offline",
        "B1-prod": None,
        "B1-stg": "Last check: offline",
    }
    ranks = {name: row["problem"]["rank"] for name, row in found.items() if row["problem"]}
    # critical (offline too, however SHISO knows it) before warning, then the one with an incident
    assert ranks["A1-prod"] < ranks["A1-stg"] == ranks["A2-stg"] == ranks["B1-stg"]
    assert ranks["B1-stg"] < workspace.mark("a warning", "warning")["rank"]


def test_the_mark_of_an_incident_needs_the_right_to_read_it(world: SimpleNamespace) -> None:
    make_incident(environment=world.envs["B1-stg"])
    found = rows(person("client-a", client=world.a))
    assert [row["problem"] for row in found.values()] == [None, None, None]
