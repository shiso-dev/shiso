"""Status and open incidents of environments: on the list, and never counting what the person
may not read."""

import csv
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from base.tenancy.models import Environment
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin
from discovery.tests.discovery_access_helpers import seed_resource
from fleet.tests.agents_helpers import make_agent, make_host
from monitoring import probes

from .alerts_helpers import make_incident
from .monitoring_helpers import agent_sample, probe_slot, run_partitions
from .test_incident_scope import person

pytestmark = pytest.mark.django_db
LIST = "/api/v1/models/tenancy.environment/"


def rows(user: Any, query: str = "") -> dict[str, dict[str, Any]]:
    response = api_as(user).get(f"{LIST}?page_size=100{query}")
    assert response.status_code == 200, response.content
    return {row["name"]: row for row in response.json()["results"]}


def numbers(user: Any) -> dict[str, int | None]:
    return {name: row["open_incidents"] for name, row in rows(user).items()}


def monitored(env: Environment, values: dict[str, int], *, age: timedelta = timedelta(0),
              heartbeat: timedelta = timedelta(0), slot: int = 0) -> None:  # fmt: skip
    """A server with an agent, an adopted service of `env` and one probe sample."""
    host = make_host()
    agent, _ = make_agent(host=host)
    agent.last_seen = timezone.now() - heartbeat
    agent.save(update_fields=["last_seen"])
    seed_resource(host, f"odoo-{env.pk}", env)
    now = timezone.now()
    run_partitions(now)
    probe_slot(env, probes.probe_id(env.pk), slot)
    sample = {f"{probes.probe_id(env.pk)}.{name}": value for name, value in values.items()}
    agent.on_samples([agent_sample(now, **sample)], now - age)


def test_a_number_never_counts_what_the_person_may_not_read(world: SimpleNamespace) -> None:
    host = make_host()  # one server for two clients
    for name in ("A1-stg", "B1-stg"):
        seed_resource(host, name, world.envs[name])
    make_incident(environment=world.envs["A1-stg"], subject="A down")
    make_incident(environment=world.envs["B1-stg"], subject="B down")
    make_incident(
        environment=world.envs["B1-stg"], event_type="agent_offline", subject="B again",
        state="acknowledged",
    )  # fmt: skip
    make_incident(host=host, event_type="agent_offline", subject="Server offline")
    a, b = person("client-a", client=world.a), person("client-b", client=world.b)

    assert numbers(a) == {"A1-stg": 1, "A1-prod": None, "A2-stg": None}
    assert numbers(b) == {"B1-stg": 2, "B1-prod": None}
    # a server's incident belongs to no environment, not even for an administrator
    boss = numbers(make_admin("boss"))
    assert boss == {"A1-stg": 1, "B1-stg": 2, "A1-prod": None, "A2-stg": None, "B1-prod": None}
    # the export holds the same numbers, and no other client's row
    export: Any = api_as(a).get("/api/v1/exports/tenancy.Environment")
    found = csv.DictReader(b"".join(export.streaming_content).decode("utf-8-sig").splitlines())
    assert {r["Environment"]: r["Incidents"] for r in found} == {
        "A1-stg": "1", "A1-prod": "", "A2-stg": ""
    }  # fmt: skip
    # filtered and opened one by one, the same
    assert rows(a, f"&client={world.b.pk}") == {}
    assert api_as(a).get(f"{LIST}{world.envs['B1-stg'].pk}").status_code == 404


def test_a_recovered_incident_is_not_counted(world: SimpleNamespace) -> None:
    make_incident(environment=world.envs["A1-stg"], state="recovered")
    assert numbers(make_admin())["A1-stg"] is None


@pytest.mark.parametrize(
    ("values", "heartbeat", "age", "word"),
    [
        ({"state": 1, "http_status": 200}, timedelta(0), timedelta(0), "Healthy"),
        ({"state": 0, "http_status": 0}, timedelta(0), timedelta(0), "Service stopped"),
        ({"state": 1, "http_status": 200}, timedelta(hours=2), timedelta(0),
         "Server offline"),
        ({"state": 1, "http_status": 200}, timedelta(0), timedelta(minutes=10), "Not known yet"),
    ],
)  # fmt: skip
def test_the_status_is_the_word_of_health(
    world: SimpleNamespace, values: dict[str, int], heartbeat: timedelta, age: timedelta, word: str
) -> None:
    monitored(world.envs["A1-stg"], values, heartbeat=heartbeat, age=age)
    admin = make_admin()
    assert rows(admin)["A1-stg"]["health_status"] == word
    url = f"{LIST}{world.envs['A1-stg'].pk}"
    assert api_as(admin).get(url).json()["health"]["status_label"] == word
    assert word in api_as(admin).get("/api/v1/views/tenancy.Environment").content.decode()


def test_an_environment_nobody_watches_is_not_called_healthy(world: SimpleNamespace) -> None:
    host = make_host()
    make_agent(host=host)  # a live agent: the last check is not old, which would be a problem
    seed_resource(host, "odoo", world.envs["A1-stg"])  # adopted, no probe
    assert rows(make_admin())["A1-stg"]["health_status"] == "Not monitored"


def test_status_and_incidents_are_columns_of_the_list(world: SimpleNamespace) -> None:
    body = api_as(make_admin()).get("/api/v1/views/tenancy.Environment").json()
    columns = {c["field"]: c for c in body["list"]["children"]}
    assert list(columns)[:4] == ["name", "kind", "health_status", "open_incidents"]
    assert columns["health_status"]["label"] == "Status"
    assert columns["open_incidents"]["label"] == "Incidents"
    assert not columns["health_status"].get("ordering")  # the database does not know it


def queries(user: Any) -> int:
    client = api_as(user)
    client.get(f"{LIST}?page_size=100")  # what only the first request reads
    with CaptureQueriesContext(connection) as found:
        assert client.get(f"{LIST}?page_size=100").status_code == 200
    return len(found.captured_queries)


def test_the_list_reads_as_much_for_40_environments_as_for_2(world: SimpleNamespace) -> None:
    def add(n: int) -> None:
        env = Environment.objects.create(
            project=world.a1, client=world.a, name=f"s{n}", kind="staging"
        )
        monitored(env, {"state": 0, "http_status": 0})
        make_incident(environment=env)

    Environment.objects.all().delete()
    admin = make_admin()
    add(0)
    add(1)
    two = queries(admin)
    for n in range(2, 40):
        add(n)
    assert queries(admin) == two
