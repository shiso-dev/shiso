"""The buttons Restart, Start and Stop in the views, "Stopped on purpose" in Health and in the
lists, two servers, and the ways out for a service that changed its place."""

# ruff: noqa: F811
import json
from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from base.tests.authority_helpers import grant
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.view_engine import access
from discovery.models import DriftProposal, Relation, Resource
from discovery.models.resource import UNCONFIRMED
from fleet.agents.models import Host
from fleet.operations.models import Operation
from fleet.tests.agents_helpers import make_agent
from monitoring import health, probes
from monitoring.ingest import environment_uuid
from monitoring.models.metric import SubjectKind
from monitoring.tests.alerts_helpers import array, minute, put_row
from monitoring.tests.monitoring_helpers import agent_sample, probe_position
from tests.test_planned_stops import BAD, Odoo
from workflows.tests.service_control_helpers import host, make_runtime
from workflows.tests.service_control_helpers import one_connection as one_connection

pytestmark = pytest.mark.django_db
MODELS = "/api/v1/models"
ENVIRONMENTS = f"{MODELS}/tenancy.environment"
RESOURCES = f"{MODELS}/discovery.resource"
ON_PURPOSE = "Stopped on purpose"


def now_minute() -> int:
    """The scenario's minute of this moment: health judges against the real clock."""
    return int((timezone.now() - minute(0)).total_seconds() // 60)


def sample(env: Any, **values: int) -> None:
    """A sample that arrives now."""
    cells = array({probe_position(0, name): value for name, value in values.items()})
    put_row(SubjectKind.ENVIRONMENT, environment_uuid(env.pk), timezone.now(), cells)


def get(user: Any, url: str) -> Any:
    response = api_as(user).get(url)
    assert response.status_code == 200, response.content
    return response.json()


def buttons(model: str) -> list[dict[str, Any]]:
    form = get(make_admin("viewer"), f"/api/v1/views/{model}")["form"]
    header = next(node for node in form["children"] if node["type"] == "header")
    return [node for node in header["children"] if node["type"] == "button"]


# --- the views -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("model", "verbs"),
    [
        (
            "tenancy.Environment",
            ["restart", "start", "stop", "request_restart", "request_start", "request_stop"],
        ),
        ("discovery.Resource", ["restart", "start", "stop"]),
    ],
)
def test_the_page_names_the_service_buttons_with_their_window(model: str, verbs: list[str]) -> None:
    found = {node["action"]: node for node in buttons(model)}
    assert set(verbs) <= set(found)
    for verb in verbs:
        node = found[verb]
        stops = verb.endswith("stop")
        assert node["dialog"] == "service", verb
        assert node["phone_menu"], verb
        assert (node["kind"] == "menu") == stops, verb
        word = verb.replace("request_", "Request ").replace("_", " ")
        assert node["label"].rstrip(".").lower() == word.lower(), verb
        assert node["label"].endswith("...") == stops, verb
        assert node["kind"] != "primary", verb


def test_on_the_environment_they_stand_between_edit_and_the_server_setup() -> None:
    plain = [node for node in buttons("tenancy.Environment") if node["kind"] != "menu"]
    order = [node["action"] for node in plain]
    assert order[0] == "edit" and order[-1] == "set_up_server", order
    between = {"restart", "start", "request_restart", "request_start"}
    assert set(order[1:-1]) == between, order


def test_the_operations_page_shows_the_reason_only_when_there_is_one() -> None:
    form = get(make_admin("viewer"), "/api/v1/views/operations.operation")["form"]

    def walk(node: dict[str, Any]) -> Any:
        yield node
        for child in node.get("children") or []:
            yield from walk(child)

    groups = [node for node in walk(form) if node["type"] == "group"]
    found = [
        child for group in groups for child in group["children"] if child.get("field") == "reason"
    ]
    assert len(found) == 1
    assert "reason" in json.dumps(found[0].get("visible"))


# --- stopped on purpose --------------------------------------------------------------------------


def answering(odoo: Odoo) -> None:
    """Its server has an agent that calls."""

    make_agent(host=odoo.host)


def stopped(world: Any, *units: str, which: str = "") -> Odoo:
    """Stopped a few minutes ago, by an operation, and seen as down since."""
    odoo = Odoo(world, *units)
    answering(odoo)
    odoo.did("stop", now_minute() - 5, which)
    sample(odoo.env, **BAD)
    return odoo


def health_of(user: Any, odoo: Odoo) -> dict[str, Any]:
    data: dict[str, Any] = get(user, f"{ENVIRONMENTS}/{odoo.env.pk}")["health"]
    return data


def test_health_calls_an_odoo_that_was_stopped_neither_well_nor_failing(world: Any) -> None:
    odoo = stopped(world)
    got = health_of(make_admin(), odoo)
    assert got["status_label"] == ON_PURPOSE
    assert got["status"] not in (*health.FAILED, "healthy", "agent_gone", "unknown")
    assert got["look"]["tone"] == "neutral"
    assert got["look"]["icon"] not in ("cross", "check", "warning", "unknown")
    layers = {layer["key"]: layer["look"] for layer in got["layers"]}
    assert layers["process"]["label"] == "Stopped"
    assert {layers["endpoint"]["label"], layers["business"]["label"]} == {"Off"}
    assert {look["tone"] for look in layers.values()} == {"neutral"}
    assert got["charts"], "the charts stay"


def test_the_list_says_the_same_word_with_no_red_mark_and_no_problem(world: Any) -> None:
    odoo = stopped(world)
    rows = get(make_admin(), f"{ENVIRONMENTS}/?page_size=100")["results"]
    row = json.dumps(next(row for row in rows if row["id"] == odoo.env.pk))
    assert ON_PURPOSE in row
    assert "danger" not in row
    assert "Service stopped" not in row


def test_with_one_of_two_services_stopped_health_says_what_fails(world: Any) -> None:
    odoo = stopped(world, "odoo-web.service", "odoo-jobs.service", which="odoo-web.service")
    got = health_of(make_admin(), odoo)
    assert got["status_label"] != ON_PURPOSE
    assert got["status"] in health.FAILED


def test_with_both_of_two_services_stopped_it_is_on_purpose(world: Any) -> None:
    odoo = Odoo(world, "odoo-web.service", "odoo-jobs.service")
    answering(odoo)
    for offset, unit in enumerate(odoo.units):
        odoo.did("stop", now_minute() - 6 + offset, unit)
    sample(odoo.env, **BAD)
    assert health_of(make_admin(), odoo)["status_label"] == ON_PURPOSE


# --- two servers ---------------------------------------------------------------------------------


def test_connected_only_when_the_agents_of_all_its_servers_are(world: Any) -> None:
    from fleet.agents.models import Agent

    odoo = Odoo(world)
    make_agent(host=odoo.host)
    other = host()
    agent, _ = make_agent(host=other)
    make_runtime(other, "odoo-second.service", [odoo.env])
    sample(odoo.env, state=1, http_status=200)
    assert health_of(make_admin(), odoo)["agent"]["connected"]
    Agent.objects.filter(pk=agent.pk).update(last_seen=timezone.now() - timedelta(hours=1))
    got = health_of(make_admin(), odoo)
    assert not got["agent"]["connected"]
    assert got["status"] == "agent_gone"


# --- a service that changed its place ------------------------------------------------------------


def labelled(model: str, label: str) -> str:
    """The action of the header's button with these words."""
    found = [node for node in buttons(model) if node["label"].rstrip(".") == label]
    assert len(found) == 1, f"no button {label!r} on {model}"
    return str(found[0]["action"])


def offered(user: Any, resource: Resource, action: str) -> bool:
    data = get(user, f"{RESOURCES}/{resource.pk}")
    return bool(data["actions"].get(action, {}).get("allowed"))


def press(user: Any, resource: Resource, action: str) -> None:
    url = f"{RESOURCES}/{resource.pk}/actions/{action}"
    body = {}
    if action == "accept_change":  # it says which change the page showed
        body = {"change": get(user, f"{RESOURCES}/{resource.pk}")["open_change_id"]}
    response = api_as(user).post(url, body, format="json")
    assert response.status_code == 200, response.content


def restart_offered(user: Any, odoo: Odoo) -> bool:
    data = get(user, f"{ENVIRONMENTS}/{odoo.env.pk}")
    return bool(data["actions"]["restart"]["allowed"])


def service_of(odoo: Odoo) -> Resource:
    return Resource.objects.get(kind="runtime", name=odoo.units[0])


def test_a_service_that_moved_is_accepted_on_its_own_page(world: Any) -> None:
    odoo = Odoo(world)
    answering(odoo)
    boss = make_admin()
    assert restart_offered(boss, odoo)
    service = service_of(odoo)
    service.attributes = {**service.attributes, "config_path": "/etc/odoo/old.conf"}
    service.status = {**service.status, "moved": {"config_path": "/etc/odoo/new.conf"}}
    service.save(update_fields=["attributes", "status"])
    change = {"from": "/etc/odoo/old.conf", "to": "/etc/odoo/new.conf"}
    proposal = DriftProposal.objects.create(
        resource=service, scan=service.last_scan, changes={"config_path": change}
    )
    assert service.judged()[1] == "moved"
    assert not restart_offered(boss, odoo)
    action = labelled("discovery.Resource", "Accept this change")
    assert offered(boss, service, action)
    press(boss, service, action)
    proposal.refresh_from_db()
    assert proposal.state == "accepted"
    assert Resource.objects.get(pk=service.pk).judged()[1] == ""
    assert restart_offered(boss, odoo)
    assert not offered(boss, service, action), "only while a proposal is open"


def test_a_database_of_a_replaced_service_is_assigned_again(world: Any) -> None:
    odoo = Odoo(world)
    answering(odoo)
    boss = make_admin()
    assert restart_offered(boss, odoo)
    service = service_of(odoo)
    serves = Relation.objects.filter(source=service, kind="serves")
    serves.update(basis=UNCONFIRMED)
    database = serves.get().target
    assert service.judged()[1] == "replaced"
    assert not restart_offered(boss, odoo)
    action = labelled("discovery.Resource", "Assign again")
    assert offered(boss, database, action)
    assert not offered(boss, service, action), "on the database, not on the service"
    press(boss, database, action)
    assert service.judged()[1] == ""
    assert restart_offered(boss, odoo)
    assert not offered(boss, database, action), "only while its service says replaced"


# --- an operation that stopped halfway -----------------------------------------------------------


def test_a_restart_that_stopped_halfway_names_the_service_whose_step_did_not_run(
    world: Any,
) -> None:
    from tests.test_service_control_ends import done, started, two_services
    from workflows import activities

    two_services(world)
    boss = make_admin()
    op, plan = started(boss, world)
    result = done(op, plan[0], "failed")
    activities.finish(str(op.pk), result["outcome"], result.get("reason", ""))
    assert Operation.objects.get(pk=op.pk).state == "failed"
    page = get(boss, f"{MODELS}/operations.operation/{op.pk}")
    second = [row for row in page["steps"] if "b.service" in json.dumps(row)]
    assert second, page["steps"]
    assert "skip" in json.dumps(second).lower() or "not run" in json.dumps(second).lower()


# --- which service a failing layer names ---------------------------------------------------------


def failing_process(user: Any, odoo: Odoo) -> str:
    """Health as this person reads it, once the Process layer is failing; as text, to find names."""
    got = health_of(user, odoo)
    assert got["status"] == "service_stopped", got["status"]
    return json.dumps(got)


def another_server(odoo: Odoo, name: str, unit: str) -> Any:
    """A second server of the environment with one Odoo service; its agent."""
    second = host()
    Host.objects.filter(pk=second.pk).update(name=name)
    agent, _ = make_agent(host=second)
    make_runtime(second, unit, [odoo.env])
    return agent


def one_service(world: Any) -> Odoo:
    odoo = Odoo(world, "odoo-hr.service")
    answering(odoo)
    sample(odoo.env, **BAD)
    return odoo


def test_a_failing_layer_names_the_only_service_on_its_server(world: Any) -> None:
    odoo = one_service(world)
    assert "odoo-hr" in failing_process(make_admin(), odoo)


def test_with_two_services_on_one_server_the_failing_layer_names_neither(world: Any) -> None:
    odoo = one_service(world)
    boss = make_admin()
    assert "odoo-hr" in failing_process(boss, odoo)
    make_runtime(odoo.host, "odoo-jobs.service", [odoo.env])
    text = failing_process(boss, odoo)
    assert "odoo-hr" not in text and "odoo-jobs" not in text


def test_two_services_on_two_servers_are_each_named(world: Any) -> None:
    odoo = Odoo(world, "odoo-hr.service")
    Host.objects.filter(pk=odoo.host.pk).update(name="web-server-1")
    first, _ = make_agent(host=odoo.host)
    second = another_server(odoo, "web-server-2", "odoo-web.service")
    probe = probes.probe_id(odoo.env.pk)
    for agent, ago in ((first, 20), (second, 0)):  # each server's agent runs its own check
        now = timezone.now()
        values = {f"{probe}.state": 0}
        agent.on_samples([agent_sample(now - timedelta(seconds=ago), **values)], now)
    text = failing_process(make_admin(), odoo)
    for words in ("web-server-1", "odoo-hr", "web-server-2", "odoo-web"):
        assert words in text, words


def test_a_service_the_reader_may_not_see_is_not_named(world: Any, monkeypatch: Any) -> None:
    odoo = one_service(world)
    reader = make_user("ops")
    grant(reader, "operations", client=world.a)
    rules = type(access.load())
    scoped = rules.scoped

    def without_services(self: Any, model: str, ctx: Any, *args: Any, **kwargs: Any) -> Any:
        found = scoped(self, model, ctx, *args, **kwargs)
        if model.lower() == "discovery.resource" and ctx.user_id == reader.pk:
            return found.exclude(kind="runtime")
        return found

    # the shipped rules show every service of an environment one sees: narrow them for this reader
    monkeypatch.setattr(rules, "scoped", without_services)
    assert "odoo-hr" in failing_process(make_admin(), odoo)
    assert "odoo-hr" not in failing_process(reader, odoo)
