"""Open incidents on the Attention page: kind `open_incident`, urgent, production first. The caller
sees exactly the incidents the Incidents list shows them (one way, decision 0162): the record rule
of the model API, never a second scoping rule. Client counts already come from `monitoring/
extensions.py` (`test_incident_attention.py`); here the two pages must also agree."""

from datetime import UTC, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from django.utils import timezone

from base.accounts.models import Grant, Role, User
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from fleet.tests.agents_helpers import make_host

from .alerts_helpers import make_incident

pytestmark = pytest.mark.django_db
ATTENTION = "/api/v1/attention?ordering=urgency&page_size=100"
INCIDENTS = "/api/v1/models/monitoring.incident/?page_size=100"
KIND = "open_incident"


def person(name: str, role: str = "functional_consultant", **scope: Any) -> User:
    user = make_user(name)
    Grant.objects.create(user=user, role=Role.objects.get(key=role), **scope)
    return user


def rows(user: User, query: str = "") -> list[dict[str, Any]]:
    response = api_as(user).get(ATTENTION + query)
    assert response.status_code == 200, response.content
    found: list[dict[str, Any]] = response.json()["results"]
    return found


def incident_rows(user: User, query: str = "") -> list[dict[str, Any]]:
    return [row for row in rows(user, query) if row["kind"] == KIND]


def on_attention(user: User) -> set[str]:
    return {row["label"] for row in incident_rows(user)}


def on_incidents_list(user: User) -> set[str]:
    response = api_as(user).get(INCIDENTS + "&state=open")
    if response.status_code in (403, 404):  # a person with no grant may not open the list at all
        return set()
    assert response.status_code == 200, response.content
    return {row["subject"] for row in response.json()["results"]}


def mixed(world: SimpleNamespace) -> dict[str, Any]:
    return {
        "a1": make_incident(environment=world.envs["A1-stg"], subject="A1 stg down"),
        "a2": make_incident(environment=world.envs["A2-stg"], subject="A2 stg down"),
        "b": make_incident(environment=world.envs["B1-stg"], subject="B1 stg down"),
        "host": make_incident(
            host=make_host(), event_type="agent_offline", subject="Server offline"
        ),
        "platform": make_incident(event_type="database_size_high", subject="Database large"),
    }


def test_an_open_incident_is_an_urgent_item_with_its_subject_opened_time_and_link(world):
    opened = timezone.now() - timedelta(hours=5)
    found = make_incident(
        environment=world.envs["A1-stg"], subject="Service down", opened_at=opened
    )
    [item] = incident_rows(make_admin("boss"))
    assert item["id"] == str(found.pk)
    assert item["label"] == "Service down"
    assert item["raised_at"].startswith(opened.astimezone(UTC).strftime("%Y-%m-%dT%H:%M"))
    assert item["route"] == f"/incidents/{found.pk}"


def test_production_incident_comes_above_a_staging_one_and_both_above_soon_items(world):
    make_incident(environment=world.envs["A1-stg"], subject="stg down")
    make_incident(environment=world.envs["A1-prod"], subject="prod down")
    listed = rows(make_admin("boss"))
    order = [row["label"] for row in listed]
    assert "prod down" in order and "stg down" in order
    assert order.index("prod down") < order.index("stg down")
    # a staging environment that was never checked is a "soon" item: an incident outranks it
    soon = [i for i, row in enumerate(listed) if row["kind"] == "unknown_environment"
            and row["label"] == "A2-stg"]  # fmt: skip
    assert soon and order.index("stg down") < soon[0]


def test_acknowledged_and_recovered_incidents_do_not_show(world):
    make_incident(environment=world.envs["A1-stg"], state="acknowledged", subject="seen")
    make_incident(environment=world.envs["A1-prod"], state="recovered", subject="over")
    make_incident(environment=world.envs["A2-stg"], subject="still open")
    assert on_attention(make_admin("boss")) == {"still open"}


def test_a_repeated_incident_is_one_item(world):
    make_incident(environment=world.envs["A1-stg"], count=3, subject="repeats")
    assert [row["label"] for row in incident_rows(make_admin("boss"))] == ["repeats"]


def test_a_person_of_one_client_never_sees_the_other_clients_incident(world):
    mixed(world)
    assert on_attention(person("client-a", client=world.a)) == {"A1 stg down", "A2 stg down"}
    assert on_attention(person("client-b", client=world.b)) == {"B1 stg down"}


def test_a_client_scoped_consultant_sees_their_clients_incident(world):
    make_incident(environment=world.envs["A1-stg"], subject="A1 stg down")
    assert on_attention(person("consultant-a", client=world.a)) == {"A1 stg down"}


def test_an_administrator_sees_every_open_incident(world):
    mixed(world)
    assert on_attention(make_admin("boss")) == {
        "A1 stg down", "A2 stg down", "B1 stg down", "Server offline", "Database large",
    }  # fmt: skip


def test_the_client_filter_keeps_that_clients_incidents_once_each(world):
    mixed(world)
    boss = make_admin("boss")
    assert {row["label"] for row in incident_rows(boss, f"&client={world.a.pk}")} == {
        "A1 stg down", "A2 stg down",
    }  # fmt: skip
    assert [row["label"] for row in incident_rows(boss, f"&client={world.b.pk}")] == ["B1 stg down"]


def test_another_clients_incident_is_absent_from_a_scoped_persons_client_filter(world):
    mixed(world)
    user = person("client-a", client=world.a)
    assert incident_rows(user, f"&client={world.b.pk}") == []
    assert {row["label"] for row in incident_rows(user, f"&client={world.a.pk}")} == {
        "A1 stg down", "A2 stg down",
    }  # fmt: skip


def test_a_server_incident_shows_where_the_incidents_list_shows_it(world):
    make_incident(host=make_host(), event_type="agent_offline", subject="Server offline")
    boss, scoped = make_admin("boss"), person("client-a", client=world.a)
    assert on_attention(boss) == {"Server offline"} == on_incidents_list(boss)
    assert on_attention(scoped) == set() == on_incidents_list(scoped)


def test_a_platform_incident_shows_where_the_incidents_list_shows_it(world):
    make_incident(event_type="database_size_high", subject="Database large")
    boss, scoped = make_admin("boss"), person("client-a", client=world.a)
    assert on_attention(boss) == {"Database large"} == on_incidents_list(boss)
    assert on_attention(scoped) == set() == on_incidents_list(scoped)


def test_attention_and_the_incidents_list_agree_for_every_kind_of_grant(world):
    mixed(world)
    both = person("both", "operations", client=world.a)
    Grant.objects.create(user=both, role=Role.objects.get(key="operations"), client=world.b)
    people = [
        make_admin("boss"),
        person("client-a", client=world.a),
        person("project-a2", project=world.a2),
        person("env-a1", environment=world.envs["A1-stg"]),
        person("ops-b", "operations", client=world.b),
        both,
        make_user("nobody"),
    ]
    for user in people:
        assert on_attention(user) == on_incidents_list(user), user.username


def test_a_person_without_the_incidents_permission_sees_none_and_attention_still_works(world):
    mixed(world)
    blind = make_user("blind")
    Grant.objects.create(
        user=blind, role=Role.objects.create(key="blind", name="Blind"), client=world.a
    )
    assert on_attention(blind) == set()
    # while the rest of the page still lists its other items for someone who may see them
    kinds = {row["kind"] for row in rows(make_admin("boss"))}
    assert KIND in kinds and len(kinds) > 1


def test_paging_with_incidents_mixed_in_is_stable_and_complete(world):
    mixed(world)
    boss = make_admin("boss")
    api = api_as(boss)
    full = [(row["kind"], row["id"]) for row in rows(boss)]
    assert sum(kind == KIND for kind, _ in full) == 5
    walked: list[tuple[str, str]] = []
    address: str | None = "/api/v1/attention?ordering=urgency&page_size=2"
    while address:
        page = api.get(address).json()
        walked += [(row["kind"], row["id"]) for row in page["results"]]
        address = page["next"]
    assert walked == full and len(set(walked)) == len(walked)


def test_the_search_matches_the_item_name_and_the_status_wording(world):
    make_incident(environment=world.envs["A1-stg"], subject="Billing down")
    make_incident(environment=world.envs["A2-stg"], subject="Mail down")
    boss = make_admin("boss")
    assert [row["label"] for row in rows(boss, "&search=billing")] == ["Billing down"]
    by_status = rows(boss, "&search=OPEN INCIDENT")
    assert {row["label"] for row in by_status} == {"Billing down", "Mail down"}
    assert {row["status"] for row in by_status} == {"Open incident"}
    assert rows(boss, "&search=no-such-item") == []
