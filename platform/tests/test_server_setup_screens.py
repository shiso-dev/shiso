"""What the screens of the server setup are given: the server's Agent permissions, the line that
allows operations, and the key that the install command carries."""

from datetime import UTC, datetime
from typing import Any

import pytest

from base.accounts.models import PersonCapability
from base.accounts.services import create_service_account
from base.tests.invitations_grants_helpers import api_as
from base.vault.models import Secret
from fleet.agents import services
from fleet.agents.models import Agent, Host
from fleet.tests.test_agent_endpoints import HEARTBEAT
from server_config import services as server_config
from tests.deploy_check_helpers import World
from tests.test_server_heartbeat import OTHER_KEY
from tests.test_server_setup import developer, world

pytestmark = pytest.mark.django_db
__all__ = ["world"]
WHEN = datetime(2027, 1, 3, 12, tzinfo=UTC)


def host_url(world: World, verb: str = "") -> str:
    return f"/api/v1/models/agents.host/{world.c.host.pk}" + (f"/actions/{verb}" if verb else "")


def permissions(world: World) -> Any:
    return api_as(world.admin).get(host_url(world)).json()["agent_permissions"]


def said(world: World, keys: list[str]) -> None:
    agent = Agent.objects.select_related("host").get(pk=world.agent.pk)
    beat = {**HEARTBEAT, "machine_id": agent.host.machine_id, "server": {"approval_keys": keys}}
    services.record_heartbeat(agent, beat)


def test_agent_permissions_say_what_the_agent_reports(world: World) -> None:
    assert permissions(world) == "Not reported yet"  # an agent that never said anything
    said(world, [])
    assert permissions(world) == "Monitoring only"
    said(world, [server_config.public_key()])
    Agent.objects.filter(pk=world.agent.pk).update(server_keys_since=WHEN)
    assert permissions(world) == "Operations allowed since 3 January 2027"
    said(world, [server_config.public_key(), OTHER_KEY])
    assert permissions(world) == "Operations allowed since 3 January 2027"  # no new yes
    said(world, [OTHER_KEY])
    assert permissions(world).startswith("Has an old key of SHISO. ")
    said(world, [])
    assert permissions(world) == "Monitoring only"
    said(world, [server_config.public_key()])
    assert not permissions(world).endswith("2027")  # a new yes has its own day


def test_the_form_names_the_field_and_the_item(world: World) -> None:
    form = api_as(world.admin).get("/api/v1/views/agents.Host").json()["form"]
    text = str(form)
    assert "Agent permissions" in text and "Allow operations…" in text
    assert "allow_operations" in text


def test_the_line_that_allows_operations(world: World) -> None:
    given = api_as(world.admin).post(host_url(world, "allow_operations"))
    key = server_config.public_key()
    assert given.status_code == 200
    # the line alone: the window shows no second copy of the key
    assert given.json() == {"command": f"sudo shiso-agent job allow server --approval-key {key}"}


def test_the_line_is_for_who_manages_servers(world: World) -> None:
    other = developer(world, discover_hosts="all")
    refused = api_as(other).post(host_url(world, "allow_operations"))
    assert refused.status_code == 409 and "allow operations" in refused.content.decode()
    bot = create_service_account(world.admin, world.admin, "bot")
    assert api_as(bot).post(host_url(world, "allow_operations")).status_code in (403, 404, 409)


def test_the_install_command_is_given_the_key(world: World) -> None:
    host = Host.objects.create(name="new-1", created_by=world.admin)
    issued = api_as(world.admin).post(
        f"/api/v1/models/agents.host/{host.pk}/actions/enrollment-tokens"
    )
    assert issued.status_code == 201
    assert issued.json()["approval_key"] == server_config.public_key()


def test_the_permission_gives_the_line_without_being_an_administrator(world: World) -> None:
    other = developer(world, discover_hosts="all")
    PersonCapability.objects.create(user=other, capability="manage_servers", level="all")
    given = api_as(other).post(host_url(world, "allow_operations"))
    assert given.status_code == 200 and server_config.public_key() in given.json()["command"]


def test_without_a_key_there_is_a_sentence_and_no_line(world: World) -> None:
    Secret.objects.filter(name=server_config.KEY_NAME).delete()
    refused = api_as(world.admin).post(host_url(world, "allow_operations"))
    assert refused.status_code == 409 and "signing key" in refused.content.decode()
    assert "--approval-key" not in refused.content.decode()
