"""M06-3 (8), owner choices Q26: open, unacknowledged incidents add to a client's attention count,
through `monitoring/extensions.py` extending `tenancy.Client.attention_count` (the shape of
`ClientFleet`); no other place. The baseline is read first: discovery adds its own items."""

import pytest

from base.accounts.models import Grant, Role, User
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from fleet.tests.agents_helpers import make_host

from .alerts_helpers import make_incident

pytestmark = pytest.mark.django_db
CLIENTS = "/api/v1/models/tenancy.client/?page_size=100"


def counts(user: User) -> dict[str, int]:
    response = api_as(user).get(CLIENTS)
    assert response.status_code == 200, response.content
    return {row["name"]: row["attention_count"] for row in response.json()["results"]}


def delta(user: User, before: dict[str, int]) -> dict[str, int]:
    return {name: n - before[name] for name, n in counts(user).items()}


def test_open_unacknowledged_incidents_count_for_the_environments_client(world):
    boss = make_admin("boss")
    before = counts(boss)
    make_incident(environment=world.envs["A1-stg"])
    make_incident(environment=world.envs["A2-stg"], event_type="endpoint_failing")
    make_incident(environment=world.envs["B1-stg"])
    assert delta(boss, before) == {"A": 2, "B": 1}


def test_an_acknowledged_or_recovered_incident_does_not_count(world):
    boss = make_admin("boss")
    before = counts(boss)
    make_incident(environment=world.envs["A1-stg"], state="acknowledged")
    make_incident(environment=world.envs["A1-prod"], state="recovered")
    assert delta(boss, before) == {"A": 0, "B": 0}


def test_a_server_or_platform_incident_belongs_to_no_client(world):
    boss = make_admin("boss")
    before = counts(boss)
    make_incident(host=make_host(), event_type="agent_offline")
    make_incident(event_type="database_size_high")
    assert delta(boss, before) == {"A": 0, "B": 0}


def test_a_person_counts_only_the_incidents_their_scope_reaches(world):
    user = make_user("env-a1")
    Grant.objects.create(
        user=user, role=Role.objects.get(key="operations"), environment=world.envs["A1-stg"]
    )
    before = counts(user)
    make_incident(environment=world.envs["A1-stg"])
    make_incident(environment=world.envs["A2-stg"], event_type="endpoint_failing")
    make_incident(environment=world.envs["B1-stg"])
    assert delta(user, before) == {"A": 1}  # client B is not in this person's list at all
