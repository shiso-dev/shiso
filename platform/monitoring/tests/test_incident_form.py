"""The incident form: "Opened" is the first failed minute, the fields stand in two groups, and the
project, environment and server are links the person may follow."""

from types import SimpleNamespace
from typing import Any

import pytest

from base.accounts.models import Grant, Role, User
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from fleet.tests.agents_helpers import make_host

from .alerts_helpers import (
    DOWN,
    HEALTHY,
    evaluate_at,
    make_incident,
    minute,
    monitored,
    pager,
    put_env,
    record_sends,
    rule,
    the_incident,
    tick,
)

pytestmark = pytest.mark.django_db
LEFT = {
    "Severity", "Kind", "Times seen", "Client", "Project", "Environment", "Server",
    "During maintenance", "Operations",
}  # fmt: skip
RIGHT = {"Opened", "Last seen", "Recovered", "Acknowledged", "Acknowledged by", "Note"}
LINKS = {
    "Project": ("/projects", "project", "project_name"),
    "Environment": ("/environments", "environment", "environment_name"),
    "Server": ("/hosts", "host", "host_name"),
}


def consultant(name: str, **scope: Any) -> User:
    user = make_user(name)
    role = Role.objects.get(key="functional_consultant")
    Grant.objects.create(user=user, role=role, **scope)
    return user


def groups(user: User) -> dict[str, dict[str, Any]]:
    """The form's groups as this person receives them: group label, then field label to node."""
    response = api_as(user).get("/api/v1/views/monitoring.Incident")
    assert response.status_code == 200, response.content
    found = [n for n in response.json()["form"]["children"] if n["type"] == "group"]
    return {group["label"]: {n["label"]: n for n in group["children"]} for group in found}


def links(user: User, incident: Any) -> dict[str, str]:
    """The links the form draws for this incident: field label to address. The web client draws a
    reference only when its `display_field` holds a name."""
    response = api_as(user).get(f"/api/v1/models/monitoring.incident/{incident.pk}")
    assert response.status_code == 200, response.content
    record = response.json()
    drawn = {}
    for fields in groups(user).values():
        for label, node in fields.items():
            if node.get("widget") != "reference":
                continue
            if not node["display_field"]:  # the value names its own addresses
                for target in record[node["field"]] or []:
                    drawn[label] = target["href"]
            elif record[node["display_field"]] is not None:
                drawn[label] = f"{node['route']}/{record[node['reference_id']]}"
    return drawn


def opens(user: User, address: str) -> bool:
    model = {"projects": "project", "environments": "environment"}
    page, pk = address.strip("/").split("/")
    name = f"tenancy.{model[page]}" if page in model else "agents.host"
    return api_as(user).get(f"/api/v1/models/{name}/{pk}").status_code == 200


# ---- Opened ----


def test_opened_is_the_first_of_the_failed_minutes(world, monkeypatch):
    pager()
    record_sends(monkeypatch)
    env = monitored(world)
    for i in range(3):
        tick(env, i, DOWN)
    found = the_incident()
    assert (found.opened_at, found.last_seen_at) == (minute(0), minute(2))


def test_opened_is_never_after_last_seen_when_the_evaluator_runs_late(world, monkeypatch):
    pager()
    record_sends(monkeypatch)
    env = monitored(world)
    for i in range(6):
        put_env(env, i, **DOWN)
    evaluate_at(5)  # its first run since the outage began
    found = the_incident()
    assert (found.count, found.opened_at, found.last_seen_at) == (3, minute(3), minute(5))


def test_a_failure_before_a_good_minute_is_not_when_it_opened(world, monkeypatch):
    pager()
    record_sends(monkeypatch)
    found = rule("service_down")
    found.failed_samples, found.good_samples = 2, 5  # the pass reads more minutes than open it
    found.save()
    env = monitored(world)
    for i, values in enumerate((DOWN, HEALTHY, DOWN, DOWN)):
        put_env(env, i, **values)
    evaluate_at(3)
    opened = the_incident()
    assert (opened.opened_at, opened.last_seen_at) == (minute(2), minute(3))


# ---- two groups ----


def test_the_form_has_two_groups_and_every_field(world):
    found = groups(make_admin("boss"))
    assert list(found) == ["What happened", "Times and people"]
    assert set(found["What happened"]) == LEFT
    assert set(found["Times and people"]) == RIGHT
    header = api_as(make_admin("chief")).get("/api/v1/views/monitoring.Incident").json()["form"]
    (bar,) = [n for n in header["children"][0]["children"] if n["type"] == "statusbar"]
    assert (bar["label"], bar["stages"]) == ("State", ["open", "acknowledged", "recovered"])


# ---- links ----


def test_project_environment_and_server_are_links_as_on_the_recipient_form(world):
    fields = groups(make_admin("boss"))["What happened"]
    for label, (route, reference_id, name) in LINKS.items():
        node = fields[label]
        assert node.get("widget") == "reference", label
        assert (node["route"], node["reference_id"], node["display_field"]) == (
            route, reference_id, name,
        )  # fmt: skip


def test_an_environments_incident_links_to_it_and_its_project_only(world):
    env, boss = world.envs["A1-stg"], make_admin("boss")
    drawn = links(boss, make_incident(environment=env))
    assert drawn == {
        "Project": f"/projects/{env.project_id}", "Environment": f"/environments/{env.pk}",
    }  # fmt: skip


def test_a_servers_incident_links_to_the_server_only(world):
    host, boss = make_host(), make_admin("boss")
    drawn = links(boss, make_incident(host=host, event_type="agent_offline"))
    assert drawn == {"Server": f"/hosts/{host.pk}"}
    assert opens(boss, drawn["Server"])


def test_a_platform_incident_has_no_links(world):
    assert links(make_admin("boss"), make_incident(event_type="database_size_high")) == {}


@pytest.mark.parametrize("scope", ["client", "project", "environment"])
def test_a_scoped_person_gets_links_only_to_what_they_may_open(world: SimpleNamespace, scope: str):
    env, other = world.envs["A1-stg"], world.envs["B1-stg"]
    reach = {"client": world.a, "project": world.a1, "environment": env}[scope]
    person = consultant(f"one-{scope}", **{scope: reach})
    drawn = links(person, make_incident(environment=env))
    assert set(drawn) == {"Project", "Environment"}
    assert all(opens(person, address) for address in drawn.values())
    assert not opens(person, f"/environments/{other.pk}")
    hidden = make_incident(environment=other)
    one = f"/api/v1/models/monitoring.incident/{hidden.pk}"
    assert api_as(person).get(one).status_code == 404
