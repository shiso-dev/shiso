"""One answer to "what is wrong here": the line, the mark, the order of the table and the Status
column of an environment all say the same."""

import csv
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from django.utils import timezone

from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin
from discovery.models import Resource
from discovery.tests.discovery_access_helpers import seed_resource
from fleet.tests.agents_helpers import make_host

from .alerts_helpers import make_incident
from .test_environment_alert import HEALTHY, fill_disk
from .test_environment_status import LIST, monitored, rows
from .test_incident_scope import person

pytestmark = pytest.mark.django_db
STOPPED = {"state": 0, "http_status": 0}


def service_stopped(env: Any) -> None:
    monitored(env, STOPPED)


def agent_gone(env: Any) -> None:
    monitored(env, HEALTHY, heartbeat=timedelta(hours=2))


def disk_full(env: Any) -> None:
    monitored(env, HEALTHY)
    fill_disk(env, 97)


def never_watched_offline(env: Any) -> None:
    resource = seed_resource(make_host(), f"old-{env.pk}", env)
    resource.last_seen = timezone.now() - timedelta(days=30)
    resource.save(update_fields=["last_seen"])


def incident(severity: str, state: dict[str, int] = HEALTHY, count: int = 1) -> Any:
    def make(env: Any) -> None:
        monitored(env, state)
        for n in range(count):
            make_incident(
                environment=env,
                severity=severity,
                subject=f"down {n}",
                event_type=("agent_offline", "disk_usage_high")[n],
            )

    return make


# kind -> the line (tone, text), the mark (tone, words), Status (word, tone of a replaced word)
MATRIX = {
    "incident": (
        incident("critical"),
        ("danger", "Agent offline"),
        ("danger", "Open incident"),
        ("Open incident", "danger"),
    ),
    "failed": (
        service_stopped,
        ("danger", "Service stopped"),
        ("danger", "Service stopped"),
        ("Service stopped", None),
    ),
    "agent_gone": (
        agent_gone,
        ("danger", "Server offline"),
        ("danger", "Server offline"),
        ("Server offline", None),
    ),
    "disk": (
        disk_full,
        ("warning", "Disk of its server: 97 % used"),
        ("warning", "Server disk 97 % full"),
        ("Server disk 97 % full", "warning"),
    ),
    "out_of_date": (
        never_watched_offline,
        ("danger", "Last check: offline"),
        ("danger", "Last check: offline"),
        ("Last check: offline", "danger"),
    ),
}


@pytest.mark.parametrize("kind", MATRIX)
def test_line_mark_and_status_say_the_same(world: SimpleNamespace, kind: str) -> None:
    make, line, mark, (word, tone) = MATRIX[kind]
    env = world.envs["A1-stg"]
    make(env)
    admin = make_admin()
    row = rows(admin)["A1-stg"]
    alert = api_as(admin).get(f"{LIST}{env.pk}").json()["alert"]
    assert (alert["tone"], alert["text"]) == line
    assert (row["problem"]["tone"], row["problem"]["label"]) == mark
    assert row["health_status"] == word
    look = row["health_status_look"]
    assert (look and look["tone"]) == tone
    assert look is None or look["label"] == word


@pytest.mark.parametrize("state", ["not_monitored", "no_fresh_reading", "server_offline"])
def test_status_is_never_grey_over_a_problem(world: SimpleNamespace, state: str) -> None:
    env = world.envs["A1-stg"]
    if state == "not_monitored":
        seed_resource(make_host(), "odoo", env)
    elif state == "no_fresh_reading":
        monitored(env, HEALTHY, age=timedelta(minutes=10))
    else:
        agent_gone(env)
    make_incident(environment=env, severity="critical")
    row = rows(make_admin())["A1-stg"]
    look = row["health_status_look"]
    if state == "server_offline":  # a failed status keeps its own word
        assert (row["health_status"], look) == ("Server offline", None)
    else:
        assert (row["health_status"], look["tone"]) == ("Open incident", "danger")


def test_the_help_at_status_explains_every_problem_word(world: SimpleNamespace) -> None:
    listed = api_as(make_admin()).get("/api/v1/views/tenancy.Environment").json()["list"]
    [status] = [c for c in listed["children"] if c.get("field") == "health_status"]
    for word in ("Open incident", "Last check: offline", "Last check: out of date"):
        assert f"\n{word}: " in status["help"]


def test_the_export_says_the_problem_words_too(world: SimpleNamespace) -> None:
    never_watched_offline(world.envs["A1-stg"])
    seed_resource(make_host(), "odoo", world.envs["A2-stg"])
    make_incident(environment=world.envs["A2-stg"], severity="critical")
    export: Any = api_as(make_admin()).get("/api/v1/exports/tenancy.Environment")
    text = b"".join(export.streaming_content).decode("utf-8-sig")
    rows_of = {row["Environment"]: row["Status"] for row in csv.DictReader(text.splitlines())}
    assert rows_of[world.envs["A1-stg"].name] == "Last check: offline"
    assert rows_of[world.envs["A2-stg"].name] == "Open incident"


def test_nothing_wrong_is_healthy_without_mark_or_line(world: SimpleNamespace) -> None:
    env = world.envs["A1-stg"]
    monitored(env, HEALTHY)
    fill_disk(env, 40)
    admin = make_admin()
    row = rows(admin)["A1-stg"]
    assert (row["health_status"], row["health_status_look"], row["problem"]) == (
        "Healthy",
        None,
        None,
    )
    assert api_as(admin).get(f"{LIST}{env.pk}").json()["alert"] is None


def test_critical_before_warning_then_the_number_of_incidents(world: SimpleNamespace) -> None:
    envs = world.envs
    incident("warning", count=2)(envs["A1-stg"])
    service_stopped(envs["A1-prod"])  # critical, no incident
    incident("critical", STOPPED)(envs["A2-stg"])  # critical, one incident
    incident("critical", count=2)(envs["B1-prod"])
    disk_full(envs["B1-stg"])
    found = rows(make_admin())
    ordered = sorted(found, key=lambda name: found[name]["problem"]["rank"])
    assert ordered == ["B1-prod", "A2-stg", "A1-prod", "A1-stg", "B1-stg"]


def test_the_disk_is_told_without_the_name_of_the_server(world: SimpleNamespace) -> None:
    env = world.envs["A1-stg"]
    disk_full(env)
    host = Resource.objects.get(environment=env).host
    row = rows(person("client-a", client=world.a))["A1-stg"]
    assert host.name not in str([row["problem"], row["health_status"]])


@pytest.mark.parametrize("needle", ["beta", "BETA-PROJECT"])
def test_search_finds_by_project_and_client_within_what_one_sees(
    world: SimpleNamespace, needle: str
) -> None:
    type(world.b).objects.filter(pk=world.b.pk).update(name="Beta")
    type(world.b1).objects.filter(pk=world.b1.pk).update(name="beta-project")
    assert set(rows(make_admin(), f"&search={needle}")) == {"B1-stg", "B1-prod"}
    assert rows(person("client-a", client=world.a), f"&search={needle}") == {}
