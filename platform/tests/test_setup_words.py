"""What pages and messages say about a server's set-up."""

import json
from typing import Any

import pytest

from base.tenancy.models import Environment
from base.tests.invitations_grants_helpers import api_as
from fleet.operations.models import Operation
from mail.models import Message
from server_config import services as server_config
from server_config import setup
from server_config.models import EnvironmentSetup
from tests.deploy_check_helpers import World
from tests.test_environment_setup_screens import said, state, url
from tests.test_server_heartbeat import OTHER_KEY
from tests.test_server_setup import applied, create, looked, world

pytestmark = pytest.mark.django_db
__all__ = ["world"]


@pytest.fixture
def allowed(world: World) -> World:
    said(world, [server_config.public_key()])
    return world


def operation_of(world: World, operation: Operation, user: Any = None) -> dict[str, Any]:
    one = f"/api/v1/models/operations.operation/{operation.pk}"
    found: dict[str, Any] = api_as(user or world.admin).get(one).json()
    return found


def messages(world: World, model: str, pk: int) -> list[dict[str, Any]]:
    found = api_as(world.admin).get(f"/api/v1/mail/threads/{model}/{pk}/messages/").json()
    return list(found["results"])


def name_of(world: World) -> str:
    return f"{world.env.project.name} / {world.env.name}"


def test_a_line_of_shiso_is_shown_in_its_own_words(allowed: World) -> None:
    applied(allowed, {"result": "done"})
    host = messages(allowed, "agents.host", allowed.c.host.pk)
    assert [(m["body"], m["created"]) for m in host if "Operations" in m["body"]] == [
        ("Operations allowed on this server. Reported by the agent.", False)
    ]
    newest = messages(allowed, "tenancy.environment", allowed.env.pk)[0]
    assert newest["body"].startswith("Set up on the server: Backups of acme_prod;")
    assert not newest["created"] and not newest["can_edit"] and not newest["can_delete"]
    assert Message.objects.get(pk=newest["id"]).kind == Message.Kind.TRACKING


def test_a_refused_setup_has_a_failed_step_and_says_why(allowed: World) -> None:
    operation = applied(allowed, {"result": "refused", "reason": "no"})
    found = operation_of(allowed, operation)
    step = found["steps"][-1]
    assert (step["state"], step["note"]) == ("failed", "The server refused.")
    assert found["server_answer"] == allowed.c.host.name


def test_an_operation_names_its_environment(allowed: World) -> None:
    operation = create(allowed, setup.APPLY, {"look": str(looked(allowed).pk)})
    found = operation_of(allowed, operation)
    assert found["title"] == f"Set up on server {allowed.c.host.name}"
    (environment,) = found["environment"]
    assert (environment["id"], environment["name"]) == (allowed.env.pk, name_of(allowed))
    api = api_as(allowed.admin)
    rows = api.get(f"/api/v1/models/operations.operation/?environment={allowed.env.pk}").json()
    assert str(operation.pk) in [row["id"] for row in rows["results"]]
    (row,) = [
        r for r in api.get("/api/v1/attention").json()["results"] if r["id"] == str(operation.pk)
    ]
    assert row["client_name"] == allowed.c.a.name
    page = api.get(url(allowed)).json()
    assert page["summary"]["latest_operation"]["id"] == str(operation.pk)
    assert page["server_setup"] == "Waiting for approval"
    assert page["server_setup_operation"] == str(operation.pk)


def test_a_persons_own_filter_finds_what_the_address_finds(allowed: World) -> None:
    operation = create(allowed, setup.APPLY, {"look": str(looked(allowed).pk)})
    api, pk = api_as(allowed.admin), allowed.env.pk

    def found(**query: Any) -> bool:
        answer = api.get("/api/v1/models/operations.operation/", query)
        assert answer.status_code == 200, answer.content
        return str(operation.pk) in [row["id"] for row in answer.json()["results"]]

    for condition, expected in (
        (["environment", "=", pk], True),
        (["environment", "in", [pk, 999_999]], True),
        (["environment", "=", 999_999], False),
        (["environment", "!=", pk], False),
        (["environment", "not in", [999_999]], True),
    ):
        assert found(domain=json.dumps([condition])) is expected, condition
    assert found(environment=pk) and not found(environment=999_999)
    options = api.get("/api/v1/views/operations.operation").json()["list"]["filter_options"]
    assert "environment" in [option["key"] for option in options]


def test_a_removal_is_named_as_that(allowed: World) -> None:
    applied(allowed, {"result": "done"})
    operation = create(allowed, setup.APPLY, {"look": str(looked(allowed, action="remove").pk)})
    assert operation_of(allowed, operation)["title"] == (
        f"Remove server setup on {allowed.c.host.name}"
    )


def test_ready_says_what_else_is_allowed_and_counts_things(allowed: World) -> None:
    looked(allowed, {"result": "ready", "text": [], "others": 2}, control=True)
    applied(allowed, {"result": "done"})
    assert state(allowed).endswith(". This Odoo's code can also reach 2 things of others.")
    assert state(allowed).startswith("Ready: backups")


def test_an_old_key_is_one_story(allowed: World) -> None:
    said(allowed, [OTHER_KEY])
    reason = api_as(allowed.admin).get(url(allowed)).json()["actions"]["set_up_server"]["reason"]
    assert reason.startswith(f"{allowed.c.host.name} has an old key of SHISO.")


def test_an_environment_named_after_its_project_says_it_once(allowed: World) -> None:
    named = f"{allowed.env.project.name} / Staging"
    Environment.objects.filter(pk=allowed.env.pk).update(name=named)
    (environment,) = operation_of(allowed, looked(allowed))["environment"]
    assert environment["name"] == named


@pytest.mark.parametrize("refusing", [looked, applied])
def test_refused_links_to_the_operation_with_the_servers_words(
    allowed: World, refusing: Any
) -> None:
    operation = refusing(allowed, {"result": "refused", "reason": "no"})
    page = api_as(allowed.admin).get(url(allowed)).json()
    assert page["server_setup"] == "Refused"
    assert page["server_setup_operation"] == str(operation.pk)
    assert operation_of(allowed, operation)["server_answer"] == allowed.c.host.name


def test_the_choices_say_that_a_setup_is_outdated(allowed: World) -> None:
    applied(allowed, {"result": "done"})
    api = api_as(allowed.admin)
    change = url(allowed, "change_server_setup")
    assert api.post(change).json()["outdated"] is False
    EnvironmentSetup.objects.update(environment_kind="development")
    assert api.post(change).json()["outdated"] is True


def test_ready_only_for_what_was_seen_since_the_server_said_yes_again(allowed: World) -> None:
    applied(allowed, {"result": "done"})
    said(allowed, [])  # `job remove server` removes every job
    assert state(allowed) == (
        "Outdated: the server allows no operations from SHISO. "
        "Open the server and choose Allow operations…"
    )
    said(allowed, [server_config.public_key()])
    assert state(allowed) == (
        "Outdated: the server was allowed again since the last check. "
        "Choose Server setup… in the gear menu."
    )
    change = url(allowed, "change_server_setup")
    assert api_as(allowed.admin).post(change).json()["outdated"] is True
    looked(allowed, {"result": "nothing", "text": []})
    assert state(allowed).startswith("Ready: backups")


def test_the_page_of_a_server_says_what_to_do_about_an_old_key(allowed: World) -> None:
    said(allowed, [OTHER_KEY])
    page = api_as(allowed.admin).get(f"/api/v1/models/agents.host/{allowed.c.host.pk}").json()
    assert page["agent_permissions"] == (
        "Has an old key of SHISO. Choose Allow operations… in the gear menu."
    )


def test_the_window_is_told_that_a_setup_waits(allowed: World) -> None:
    api = api_as(allowed.admin)
    assert api.post(url(allowed, "set_up_server")).json()["waiting"] is None
    operation = create(allowed, setup.APPLY, {"look": str(looked(allowed).pk)})
    assert api.post(url(allowed, "set_up_server")).json()["waiting"] == str(operation.pk)
