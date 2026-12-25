"""The line under an environment's name: the worst thing that is wrong, and only while it is."""

from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from django.utils import timezone

from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.view_engine.checks import check_views

from .alerts_helpers import make_incident
from .monitoring_helpers import agent_sample
from .test_environment_status import LIST, monitored
from .test_incident_scope import person

pytestmark = pytest.mark.django_db
HEALTHY = {"state": 1, "http_status": 200}


def alert(user: Any, env: Any) -> Any:
    response = api_as(user).get(f"{LIST}{env.pk}")
    assert response.status_code == 200, response.content
    return response.json()["alert"]


def fill_disk(env: Any, percent: int) -> None:
    from discovery.models import Resource

    agent = Resource.objects.get(environment=env).host.agents.get()
    now = timezone.now() + timedelta(seconds=1)
    sample = {"host.disk_used_bytes": percent, "host.disk_total_bytes": 100}
    agent.on_samples([agent_sample(now, **sample)], now)


def test_the_views_pass_the_system_check() -> None:
    assert check_views() == []


def test_nothing_while_nothing_is_wrong(world: SimpleNamespace) -> None:
    admin = make_admin()
    assert alert(admin, world.envs["A1-prod"]) is None  # not monitored is not a problem
    monitored(world.envs["A1-stg"], HEALTHY)
    fill_disk(world.envs["A1-stg"], 84)
    assert alert(admin, world.envs["A1-stg"]) is None


def test_the_worst_incident_with_the_count_of_the_others(world: SimpleNamespace) -> None:
    env = world.envs["A1-stg"]
    monitored(env, {"state": 0, "http_status": 0})
    make_incident(environment=env, severity="warning", subject="Slow")
    # an incident's title is the environment's name, which the page says already: the line says what
    worst = make_incident(
        environment=env, event_type="agent_offline", severity="critical", subject=str(env)
    )
    make_incident(
        environment=env, event_type="disk_usage_high", severity="info", state="acknowledged"
    )
    assert alert(make_admin(), env) == {
        "tone": "danger",
        "icon": "warning",
        "text": "Agent offline",
        "href": f"/incidents/{worst.pk}",
        "more": 2,
        "tab": "incidents_tab",
    }


def test_then_a_status_that_failed_in_the_words_of_health(world: SimpleNamespace) -> None:
    env = world.envs["A1-stg"]
    monitored(env, {"state": 0, "http_status": 0})
    fill_disk(env, 96)
    assert alert(make_admin(), env) == {
        "tone": "danger",
        "icon": "cross",
        "text": "Service stopped",
        "href": None,
        "more": 0,
        "tab": "",
    }


@pytest.mark.parametrize("percent", [85, 96])
def test_then_the_disk_of_its_server_without_the_servers_name(
    world: SimpleNamespace, percent: int
) -> None:
    env = world.envs["A1-stg"]
    monitored(env, HEALTHY)
    fill_disk(env, percent)
    found = alert(person("client-a", client=world.a), env)
    assert found == {
        "tone": "warning",
        "icon": "warning",
        "text": f"Disk of its server: {percent} % used",
        "href": None,
        "more": 0,
        "tab": "",
    }


def test_another_clients_incident_never_stands_in_the_line(world: SimpleNamespace) -> None:
    make_incident(environment=world.envs["B1-stg"], subject="B secret")
    make_incident(environment=world.envs["A1-stg"], state="recovered")
    a = person("client-a", client=world.a)
    assert alert(a, world.envs["A1-stg"]) is None
    assert api_as(a).get(f"{LIST}{world.envs['B1-stg'].pk}").status_code == 404
