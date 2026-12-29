"""The Incidents tab of a server and of an environment. It is the engine's one related-records
widget pointed at the Incidents list, so it shows what that list shows the person, filtered to the
record. The Operations tabs use the same widget."""

from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from django.utils import timezone

from base.accounts.models import Grant, Role, RoleCapability
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from fleet.operations.models import OperationTarget
from fleet.tests.agents_helpers import make_host, make_operation

from .alerts_helpers import make_incident

pytestmark = pytest.mark.django_db
INCIDENTS = "/api/v1/models/monitoring.incident/"
OPERATIONS = "/api/v1/models/operations.operation/"
VIEWS = {"environment": "tenancy.Environment", "host": "agents.Host"}


def tabs(api: Any, model: str) -> dict[str, dict[str, Any]]:
    form: dict[str, Any] = api.get(f"/api/v1/views/{model}").json()["form"]
    return {n["key"]: n for n in form["children"] if n["type"] == "tab"}


def related(api: Any, target: str, key: str) -> dict[str, Any]:
    field: dict[str, Any]
    (field,) = tabs(api, VIEWS[target])[key]["children"]
    return field


@pytest.mark.parametrize("target", ["environment", "host"])
def test_both_forms_declare_the_incidents_tab_with_the_one_related_widget(target):
    api = api_as(make_admin("boss"))
    # `source` puts its tab Code between the two
    order = [tab for tab in tabs(api, VIEWS[target]) if tab != "code"]
    assert order.index("incidents_tab") == order.index("operations") - 1
    field = related(api, target, "incidents_tab")
    assert (field["widget"], field["route"], field["target_filter"]) == (
        "related_records", "/incidents", target,
    )  # fmt: skip
    assert not field.get("ordering")  # the list's own order
    assert (field["related"]["endpoint"], field["related"]["label"]) == (INCIDENTS, "Incidents")
    card = field["related"]["card"]
    assert (card["title"], card["statuses"], card["tag"]) == ("subject", "severity", "state")
    assert card["time"] == "last_seen_at"
    assert card["looks"]["recovered"]["label"] == "Recovered"
    operations = related(api, target, "operations")
    assert (operations["widget"], operations["route"]) == ("related_records", "/operations")
    assert (operations["related"]["endpoint"], operations["related"]["label"]) == (
        OPERATIONS, "Operations",
    )  # fmt: skip


def rows(api: Any, target: str, record: Any) -> list[str]:
    """The request the tab makes, built from the person's own view answer."""
    field = related(api, target, "incidents_tab")
    query = {field["target_filter"]: record.pk, "page_size": 5}
    found = api.get(field["related"]["endpoint"], query)
    assert found.status_code == 200, found.content
    return [row["subject"] for row in found.json()["results"]]


def test_the_tab_shows_the_records_own_incidents_active_first_then_newest(world):
    env, other = world.envs["A1-stg"], world.envs["A2-stg"]
    earlier = timezone.now() - timedelta(hours=1)
    make_incident(environment=env, state="recovered", subject="recovered")
    make_incident(environment=env, subject="old open", opened_at=earlier)
    make_incident(environment=env, event_type="endpoint_failing", subject="new open")
    make_incident(environment=other, subject="elsewhere")
    host, other_host = make_host(), make_host("other")
    make_incident(host=host, event_type="agent_offline", subject="host down")
    make_incident(host=other_host, event_type="agent_offline", subject="other host down")
    api = api_as(make_admin("boss"))
    assert rows(api, "environment", env) == ["new open", "old open", "recovered"]
    assert rows(api, "host", host) == ["host down"]


@pytest.mark.parametrize("scope", ["client", "environment"])
def test_a_scoped_person_never_sees_another_records_incidents_in_the_tab(world, scope):
    mine, sibling, foreign = (world.envs[name] for name in ("A1-stg", "A2-stg", "B1-stg"))
    for env, name in ((mine, "mine"), (sibling, "sibling"), (foreign, "foreign")):
        make_incident(environment=env, subject=name)
    host = make_host()
    make_incident(host=host, event_type="agent_offline", subject="host down")
    user = make_user("scoped")
    where = {"client": world.a} if scope == "client" else {"environment": mine}
    Grant.objects.create(user=user, role=Role.objects.get(key="functional_consultant"), **where)
    api = api_as(user)
    assert rows(api, "environment", mine) == ["mine"]
    assert rows(api, "environment", foreign) == []
    assert rows(api, "environment", sibling) == (["sibling"] if scope == "client" else [])
    # a server's own incidents are the list's: administrators
    field = related(api_as(make_admin("boss")), "host", "incidents_tab")
    found = api.get(field["related"]["endpoint"], {field["target_filter"]: host.pk})
    assert found.json()["count"] == 0 and found.json()["results"] == []


def person(name: str, capability: str = "", client: Any = None) -> Any:
    """Someone whose one role holds one capability, or none at all."""
    role = Role.objects.create(key=name, name=name)
    if capability:
        RoleCapability.objects.create(role=role, capability=capability, level="all")
    user = make_user(name)
    Grant.objects.create(user=user, role=role, client=client)
    return user


def test_a_person_who_may_not_read_incidents_gets_no_tab_and_no_word_of_it(world):
    env = world.envs["A1-stg"]
    make_incident(environment=env, subject="mine")
    api = api_as(person("blind", client=world.a))
    answer = api.get(f"/api/v1/views/{VIEWS['environment']}")
    # without "View projects" there is no environment form at all, so no tab on it
    assert answer.status_code == 404 and "incident" not in answer.content.decode().lower()
    found = api.get(INCIDENTS, {"environment": env.pk})
    assert found.status_code == 403 or found.json()["count"] == 0


def test_a_servers_incidents_tab_is_for_administrators_who_alone_may_see_its_incidents(world):
    host = make_host()
    make_incident(host=host, event_type="agent_offline", subject="host down")
    make_incident(environment=world.envs["A1-stg"], subject="on A")
    make_incident(environment=world.envs["B1-stg"], subject="on B")
    user = person("server-reader", "discover_hosts")
    seer = Role.objects.create(key="seer", name="seer")
    RoleCapability.objects.create(role=seer, capability="view_inventory", level="all")
    Grant.objects.create(user=user, role=seer, client=world.a)
    api = api_as(user)
    found = tabs(api, VIEWS["host"])
    assert "incidents_tab" not in found and "operations" in found
    assert api.get(INCIDENTS, {"host": host.pk}).json()["count"] == 0
    assert [row["subject"] for row in api.get(INCIDENTS).json()["results"]] == ["on A"]
    assert "incidents_tab" in tabs(api_as(make_admin("boss")), VIEWS["host"])


def test_an_environments_operations_tab_lists_only_its_own_operations(world: SimpleNamespace):
    env, other = world.envs["A1-stg"], world.envs["A2-stg"]
    made = []
    for target in (env, other):
        operation = make_operation()
        OperationTarget.objects.create(
            operation=operation, target_environment=target, client=target.client
        )
        made.append(operation)
    api = api_as(make_admin("boss"))
    field = related(api, "environment", "operations")
    found = api.get(field["related"]["endpoint"], {field["target_filter"]: env.pk})
    assert [row["id"] for row in found.json()["results"]] == [str(made[0].pk)]
