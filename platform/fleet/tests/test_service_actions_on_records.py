"""Restart, start and stop as actions of an environment and of an Odoo service: which of them a
record offers to whom, when one is grey and why, and that asking writes nothing."""

# ruff: noqa: F811
from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from base.accounts.models import PersonCapability, User
from base.audit.models import AuditEvent
from base.tests.authority_helpers import grant
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.tests.operations_helpers import env_target
from discovery.models import Resource
from fleet.agents.models import Agent
from fleet.operations.models import Operation, OutboxEvent
from fleet.tests.agents_helpers import make_agent
from workflows.tests.service_control_helpers import host, make_runtime

pytestmark = pytest.mark.django_db
VERBS = ["restart", "start", "stop"]
KEYS = [*VERBS, *(f"request_{v}" for v in VERBS)]
RUNNING = {"active_state": "active", "sub_state": "running", "main_pid": 7}
STOPPED = {"active_state": "inactive", "sub_state": "dead", "main_pid": 0}


class Server:
    """One server with a live agent and the Odoo of client A's staging."""

    def __init__(self, world: Any, status: dict[str, Any] = RUNNING) -> None:
        self.world, self.env = world, world.envs["A1-stg"]
        self.host = host()
        self.agent, _ = make_agent(host=self.host)
        self.heard(timezone.now())
        self.service = self.add("odoo-a.service", status=status)

    def heard(self, when: Any) -> None:
        Agent.objects.filter(pk=self.agent.pk).update(last_seen=when)

    def add(self, unit: str, env: Any = None, status: dict[str, Any] = RUNNING) -> Resource:
        runtime = make_runtime(self.host, unit, [env or self.env])
        runtime.status = dict(status)
        runtime.save(update_fields=["status"])
        return runtime


def person(name: str, role: str, world: Any, level: str = "") -> User:
    user = make_user(name)
    grant(user, role, client=world.a)
    if level:
        PersonCapability.objects.create(user=user, capability="restart_service", level=level)
    return user


def env_url(env: Any) -> str:
    return f"/api/v1/models/tenancy.environment/{env.pk}"


def states(user: Any, url: str) -> dict[str, dict[str, Any]]:
    response = api_as(user).get(url)
    assert response.status_code == 200, response.content
    found = response.json()["actions"]
    return {key: found[key] for key in KEYS if key in found}


def buttons(user: Any, url: str) -> dict[str, str]:
    """The buttons shown: {key: "" or why it is grey}."""
    return {
        key: "" if state["allowed"] else state["reason"]
        for key, state in states(user, url).items()
        if not state.get("hidden")
    }


def press(user: Any, url: str, key: str) -> Any:
    return api_as(user).post(f"{url}/actions/{key}", {}, format="json")


@pytest.mark.parametrize(
    ("status", "verbs"),
    [(RUNNING, ["restart", "stop"]), (STOPPED, ["start"]), ({}, VERBS)],
)
def test_the_buttons_follow_what_the_odoo_does_now(world, status, verbs):
    server = Server(world, status)
    developer = person("dev", "developer", world)
    assert buttons(developer, env_url(server.env)) == dict.fromkeys(verbs, "")


def test_a_running_and_a_stopped_service_offer_all_three(world):
    server = Server(world)
    server.add("odoo-second.service", status=STOPPED)
    developer = person("dev", "developer", world)
    assert buttons(developer, env_url(server.env)) == dict.fromkeys(VERBS, "")


@pytest.mark.parametrize(
    ("role", "level", "env", "expected"),
    [
        ("developer", "", "A1-stg", ["restart", "stop"]),
        ("functional_consultant", "", "A1-stg", ["request_restart", "request_stop"]),
        ("developer", "", "A1-prod", ["request_restart", "request_stop"]),
        ("operations", "", "A1-prod", ["restart", "stop"]),
        ("developer", "none", "A1-stg", []),
    ],
)
def test_who_does_it_and_who_asks_get_different_words(world, role, level, env, expected):
    server = Server(world)
    server.add("odoo-prod.service", world.envs["A1-prod"])
    user = person("p", role, world, level)
    url = env_url(world.envs[env])
    assert buttons(user, url) == dict.fromkeys(expected, "")
    for key in set(KEYS) - set(expected):
        assert press(user, url, key).status_code == 403, key


def test_an_environment_without_an_odoo_service_has_no_button(world):
    server = Server(world)
    developer = person("dev", "developer", world)
    assert buttons(developer, env_url(server.env)) != {}
    assert buttons(developer, env_url(world.envs["A2-stg"])) == {}


@pytest.mark.parametrize(
    ("verb", "state", "words"),
    [
        ("restart", "waiting_for_approval", "A restart is waiting for approval."),
        ("stop", "running", "A stop is running."),
    ],
)
def test_the_buttons_are_grey_while_one_operation_is_open(world, verb, state, words):
    server = Server(world)
    developer = person("dev", "developer", world)
    url = env_url(server.env)
    open_one = post(developer, server, verb)
    assert open_one.status_code == 202, open_one.content
    Operation.objects.filter(action_type__startswith="core.service.").update(state=state)
    assert buttons(developer, url) == {"restart": words, "stop": words}
    colleague = person("fc", "functional_consultant", world)
    assert buttons(colleague, url) == {"request_restart": words, "request_stop": words}
    refused = press(developer, url, "restart")
    assert refused.status_code == 409 and words in refused.content.decode()


def test_the_buttons_are_grey_when_the_servers_agent_is_offline(world):
    server = Server(world)
    server.heard(timezone.now() - timedelta(days=1))
    developer = person("dev", "developer", world)
    words = "The server is offline."
    assert buttons(developer, env_url(server.env)) == {"restart": words, "stop": words}


def test_a_refusal_of_the_plan_greys_the_button_and_names_no_other_client(world):
    server = Server(world)
    make_runtime(server.host, "odoo-both.service", [server.env, world.envs["B1-stg"]])
    developer = person("dev", "developer", world)
    found = buttons(developer, env_url(server.env))
    assert found and all("shared by more than one environment" in why for why in found.values())
    assert "B1-stg" not in str(found)


def answer(user: Any, url: str, key: str) -> dict[str, Any]:
    response = press(user, url, key)
    assert response.status_code == 200, response.content
    data: dict[str, Any] = response.json()
    return data


@pytest.mark.parametrize(
    ("role", "env", "key", "request_", "code"),
    [
        ("functional_consultant", "A1-stg", "request_restart", True, False),
        ("developer", "A1-stg", "restart", False, False),
        ("administrator", "A1-prod", "restart", False, True),
        ("operations", "A1-prod", "restart", False, False),
        ("developer", "A1-prod", "request_restart", True, False),
    ],
)
def test_asking_answers_what_the_window_needs_and_writes_nothing(
    world, role, env, key, request_, code
):
    server = Server(world)
    server.add("odoo-prod.service", world.envs["A1-prod"])
    user = make_admin() if role == "administrator" else person("p", role, world)
    before = (AuditEvent.objects.count(), OutboxEvent.objects.count())
    said = answer(user, env_url(world.envs[env]), key)
    assert said["request"] is request_
    assert said["production"] is (env == "A1-prod")
    assert said["code"] is code
    assert isinstance(said["consequence"], str) and said["consequence"].endswith(".")
    unit = "odoo-prod.service" if env == "A1-prod" else "odoo-a.service"
    assert unit in str(said["services"])
    # the server is named to who may discover servers, which here is the administrator only
    assert (server.host.name in str(said["services"])) is (role == "administrator")
    if request_ or (env == "A1-prod" and not code):
        assert said["answered_by"]
    assert not Operation.objects.filter(action_type__startswith="core.service.").filter(
        principal=user
    )
    assert (AuditEvent.objects.count(), OutboxEvent.objects.count()) == before


def post(user: Any, server: Server, verb: str) -> Any:
    body = {"action_type": f"core.service.{verb}", "action_version": 1, "arguments": {},
            "targets": [env_target(server.env)]}  # fmt: skip
    return api_as(user).post(
        "/api/v1/models/operations.operation/",
        body,
        format="json",
        HTTP_IDEMPOTENCY_KEY=f"{user.pk}-{verb}",
    )


def service_url(service: Resource) -> str:
    return f"/api/v1/models/discovery.resource/{service.pk}"


def test_the_page_of_a_service_offers_them_to_who_may_control_its_server(world):
    server = Server(world)
    url = service_url(server.service)
    admin = make_admin()
    assert buttons(admin, url) == {"restart": "", "stop": ""}
    developer = person("dev", "developer", world)
    assert buttons(developer, env_url(server.env))  # they exist where the person may use them
    if api_as(developer).get(url).status_code != 404:  # the page may be none of theirs at all
        assert buttons(developer, url) == {}
    said = answer(admin, url, "restart")
    assert said["request"] is False and "odoo-a.service" in str(said["services"])
    assert not Operation.objects.filter(principal=admin).exists()


def test_a_database_has_none_of_these_buttons(world):
    Server(world)
    admin = make_admin()
    assert buttons(admin, service_url(Resource.objects.filter(kind="runtime").get())) != {}
    assert buttons(admin, service_url(Resource.objects.filter(kind="database").get())) == {}


def test_control_services_is_shown_where_access_is_managed(world):
    response = api_as(make_admin()).get("/api/v1/views/accounts.Role")
    assert response.status_code == 200, response.content
    text = response.content.decode()
    assert "Approve or reject changes to production environments." in text  # a shown one
    assert "Control services" in text
    assert "At Can request, somebody else has to approve it." in text
