"""Project cards, the card and filter of environments, and the order of incidents: what is wrong,
as far as the person may read it."""

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
from django.db import connection
from django.db.models import Q
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from base.tenancy.models import Environment, Project
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.view_engine import access
from base.view_engine.domains import to_q
from fleet.tests.agents_helpers import make_host

from .alerts_helpers import make_incident
from .test_environment_status import monitored
from .test_incident_scope import person

pytestmark = pytest.mark.django_db
PROJECTS = "/api/v1/models/tenancy.project/"
ENVIRONMENTS = "/api/v1/models/tenancy.environment/"
INCIDENTS = "/api/v1/models/monitoring.incident/"
UP = {"state": 1, "http_status": 200}
DOWN = {"state": 0, "http_status": 0}


@pytest.fixture
def deaf(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nobody may read incidents."""
    real = type(access.load()).refusal

    def refusal(self: Any, model: str, operation: str, ctx: Any) -> str | None:
        if model == "monitoring.Incident":
            return "no"
        return real(self, model, operation, ctx)

    monkeypatch.setattr(type(access.load()), "refusal", refusal)


def cards(user: Any) -> dict[str, tuple[str, str | None]]:
    response = api_as(user).get(f"{PROJECTS}?page_size=100")
    assert response.status_code == 200, response.content
    return {
        row["name"]: (row["environment_health"], (row["environment_health_look"] or {}).get("tone"))
        for row in response.json()["results"]
    }


def test_a_card_says_how_many_environments_have_a_problem(world: SimpleNamespace) -> None:
    monitored(world.envs["A1-stg"], DOWN)
    monitored(world.envs["A1-prod"], UP)
    make_incident(environment=world.envs["A1-prod"], severity="warning")
    monitored(world.envs["A2-stg"], UP)
    monitored(world.envs["B1-stg"], UP)
    Project.objects.create(client=world.a, name="Empty")

    found = cards(make_admin("boss"))
    assert found["A1"] == ("2 with a problem", "danger")
    assert found["A2"] == ("All healthy", "success")
    assert found["B1"] == ("1 not monitored", "neutral")
    assert found["Empty"] == ("", None)
    assert set(cards(person("client-b", client=world.b))) == {"B1"}


def test_a_card_counts_only_what_the_person_may_see(world: SimpleNamespace) -> None:
    make_incident(environment=world.envs["A1-stg"], severity="warning")
    make_incident(environment=world.envs["A1-prod"], severity="critical")
    one = person("env-a1", environment=world.envs["A1-stg"])
    assert cards(one)["A1"] == ("1 with a problem", "warning")


def test_a_card_says_nothing_of_incidents_a_person_may_not_read(
    world: SimpleNamespace, deaf: None
) -> None:
    make_incident(environment=world.envs["A1-stg"])
    assert cards(person("client-a", client=world.a))["A1"] == ("2 not monitored", "neutral")


def test_the_cards_take_as_many_queries_for_30_projects_as_for_3(world: SimpleNamespace) -> None:
    admin = make_admin("boss")

    def add(n: int) -> None:
        project = Project.objects.create(client=world.a, name=f"p{n}")
        env = Environment.objects.create(
            project=project, client=world.a, name=f"s{n}", kind="staging"
        )
        monitored(env, DOWN)
        make_incident(environment=env)

    def queries() -> int:
        client = api_as(admin)
        client.get(f"{PROJECTS}?page_size=100")  # what only the first request reads
        with CaptureQueriesContext(connection) as found:
            assert client.get(f"{PROJECTS}?page_size=100").status_code == 200
        return len(found.captured_queries)

    Environment.objects.all().delete()
    Project.objects.all().delete()
    for n in range(3):
        add(n)
    three = queries()
    for n in range(3, 30):
        add(n)
    assert queries() == three


def test_the_card_reads_the_new_field(world: SimpleNamespace) -> None:
    api = api_as(make_admin())
    card = api.get("/api/v1/views/tenancy.Project").json()["card"]
    assert card["statuses"] == "environment_health"
    card = api.get("/api/v1/views/tenancy.Environment").json()["card"]
    assert (card["statuses"], card["tag"], card["tag_widget"]) == (
        "health_status", "kind", "environment_type",
    )  # fmt: skip
    assert card["looks"]["Healthy"]["tone"] == "success"


def filtered(user: Any) -> set[str]:
    response = api_as(user).get(f"{ENVIRONMENTS}?page_size=100&filter=open_incidents")
    assert response.status_code == 200, response.content
    return {row["name"] for row in response.json()["results"]}


def filter_keys(user: Any) -> set[str]:
    body = api_as(user).get("/api/v1/views/tenancy.Environment").json()
    return {node["key"] for node in body["filters"]["children"]}


def test_with_open_incidents_finds_by_the_persons_record_rules(world: SimpleNamespace) -> None:
    make_incident(environment=world.envs["A1-stg"])
    make_incident(environment=world.envs["A1-stg"], event_type="agent_offline")
    make_incident(environment=world.envs["A2-stg"], state="acknowledged")
    make_incident(environment=world.envs["A1-prod"], state="recovered")
    make_incident(environment=world.envs["B1-stg"])
    boss = make_admin("boss")
    assert filtered(boss) == {"A1-stg", "A2-stg", "B1-stg"}
    assert filtered(person("client-a", client=world.a)) == {"A1-stg", "A2-stg"}
    assert "open_incidents" in filter_keys(boss)
    export: Any = api_as(boss).get("/api/v1/exports/tenancy.Environment?filter=open_incidents")
    assert len(b"".join(export.streaming_content).splitlines()) == 4


def test_without_open_incidents_finds_the_rest_also_beside_a_servers_incident(
    world: SimpleNamespace,
) -> None:
    make_incident(environment=world.envs["A1-stg"])
    make_incident(host=make_host())
    request: Any = SimpleNamespace(user=make_admin("boss"))
    fields = {"open_incidents": lambda: cast(Any, Environment).with_open_incidents(request)}
    found = Environment.objects.filter(to_q([["open_incidents", "=", False]], fields))
    assert found.count() == Environment.objects.count() - 1


def test_the_filter_finds_nothing_for_who_may_not_read_incidents(
    world: SimpleNamespace, deaf: None
) -> None:
    make_incident(environment=world.envs["A1-stg"])
    assert filtered(person("client-a", client=world.a)) == set()


def test_the_filter_is_not_there_without_the_group_of_its_field(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    computed = cast(Any, Environment)._computed
    closed = replace(computed["open_incidents"], groups="administrator")
    monkeypatch.setitem(computed, "open_incidents", closed)
    one = person("client-a", client=world.a)
    assert "open_incidents" not in filter_keys(one)
    export = "/api/v1/exports/tenancy.Environment?"
    for url in (f"{ENVIRONMENTS}?", f"{ENVIRONMENTS}?group_by=kind&", export):
        assert api_as(one).get(f"{url}filter=open_incidents").status_code == 400, url


def test_a_filter_named_many_times_is_applied_once(world: SimpleNamespace) -> None:
    def queries(times: int) -> int:
        client = api_as(one)
        with CaptureQueriesContext(connection) as found:
            keys = ",".join(["open_incidents"] * times)
            assert client.get(f"{ENVIRONMENTS}?filter={keys}").status_code == 200
        return len(found.captured_queries)

    one = person("client-a", client=world.a)
    queries(1)  # what only the first request reads
    assert queries(50) == queries(1)


def listed(user: Any, query: str) -> list[str]:
    url: str | None = f"{INCIDENTS}?{query}"
    found: list[str] = []
    client = api_as(user)
    while url:
        response = client.get(url)
        assert response.status_code == 200, response.content
        found += [row["subject"] for row in response.json()["results"]]
        url = response.json()["next"]
    return found


def test_incidents_are_listed_worst_first_then_newest_also_over_pages(
    world: SimpleNamespace,
) -> None:
    env = world.envs["A1-stg"]
    now = timezone.now()

    def add(subject: str, severity: str, hours: int, event: str, state: str = "open") -> None:
        make_incident(
            environment=env, subject=subject, severity=severity, state=state,
            event_type=event, opened_at=now - timedelta(hours=hours),
        )  # fmt: skip

    add("old warning", "warning", 5, "disk_usage_high")
    add("info", "info", 1, "agent_offline")
    add("critical", "critical", 9, "service_down")
    add("new warning", "warning", 2, "endpoint_failing", "acknowledged")
    add("over", "critical", 1, "business_check_failing", "recovered")
    worst_first = ["critical", "new warning", "old warning", "info", "over"]
    boss = make_admin("boss")
    assert listed(boss, f"environment={env.pk}&page_size=2") == worst_first
    assert listed(boss, "page_size=100") == worst_first
    # the line under the name and the tab's first row are the same incident
    alert = api_as(boss).get(f"{ENVIRONMENTS}{env.pk}").json()["alert"]
    first = api_as(boss).get(f"{INCIDENTS}?environment={env.pk}").json()["results"][0]
    assert alert["href"] == f"/incidents/{first['id']}"


def test_the_tabs_leave_the_order_to_the_list_and_their_card_says_the_severity(
    world: SimpleNamespace,
) -> None:
    api = api_as(make_admin())
    form = api.get("/api/v1/views/tenancy.Environment").json()["form"]
    (tab,) = [n for n in form["children"] if n["key"] == "incidents_tab"]
    (field,) = tab["children"]
    assert not field.get("ordering")
    card = field["related"]["card"]
    assert (card["statuses"], card["tag"]) == ("severity", "state")
    assert card["looks"]["critical"]["tone"] == "danger"
    assert card["looks"]["open"]["label"] == "Open"


def test_a_searched_field_is_only_compared_with_false() -> None:
    fields = {"open_incidents": lambda: Q(pk=1)}
    assert to_q([["open_incidents", "=", False]], fields) == ~Q(pk=1)
    with pytest.raises(ValueError, match="compared with False"):
        to_q([["open_incidents", "=", True]], fields)


def test_a_recovered_incident_sends_a_grey_severity(world: SimpleNamespace) -> None:
    env = world.envs["A1-stg"]
    open_one = make_incident(environment=env, severity="critical")
    over = make_incident(
        environment=env, severity="critical", state="recovered", event_type="agent_offline"
    )
    rows = api_as(make_admin("grey-admin")).get(INCIDENTS).json()["results"]
    looks = {row["id"]: row["severity_look"] for row in rows}
    assert looks[open_one.pk] is None
    assert looks[over.pk] == {"label": "Critical", "tone": "neutral", "icon": "warning"}
