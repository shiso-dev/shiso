"""What a server setup may and may not do when somebody holds the agent or loses a right."""

from typing import Any

import pytest
from django.core.exceptions import ValidationError

from base.accounts.models import PersonCapability
from base.audit.models import AuditEvent
from base.tests.invitations_grants_helpers import api_as
from discovery.models import Resource
from fleet.agents.models import Agent
from mail.models import Message
from server_config import checks, setup
from server_config import services as server_config
from server_config.models import EnvironmentSetup
from tests.test_server_setup import (
    applied,
    approve,
    create,
    database,
    developer,
    end,
    look,
    looked,
    start,
    world,
)
from tests.test_server_setup_services import FIRST, choices, service

pytestmark = pytest.mark.django_db
__all__ = ["world"]


def current_key(world: Any) -> None:
    Agent.objects.filter(pk=world.agent.pk).update(server_keys=[server_config.public_key()])


def heartbeat(world: Any, keys: list[str]) -> None:
    agent = Agent.objects.get(pk=world.agent.pk)
    before, agent.server_keys = agent.server_keys, keys
    agent.save(update_fields=["server_keys"])
    agent.on_server_keys(before)


def row(world: Any, **changes: Any) -> EnvironmentSetup:
    values = {
        "environment": world.env, "host": world.c.host, "unit": FIRST, "part": "backup",
        "database": "acme_prod", "database_number": database(world), "set_up": True,
        "environment_kind": world.env.kind, **changes,
    }  # fmt: skip
    return EnvironmentSetup.objects.create(**values)


def shared(world: Any, monkeypatch: Any) -> None:
    both = {world.env.pk, world.other.pk}
    monkeypatch.setattr(Resource, "judged", lambda self: (both, ""))


def test_changed_keys_say_one_message_an_hour_and_keep_the_records(world: Any) -> None:
    key = server_config.public_key()
    row(world)
    for keys in ([key], [], [key], []):
        heartbeat(world, keys)
    host = world.c.host
    said = Message.objects.filter(
        model=host._meta.label_lower,
        record_id=str(host.pk),
        body__endswith="Reported by the agent.",
    )
    assert said.count() == 1  # the server's own "Created" is another message
    assert AuditEvent.objects.filter(action__startswith="server_config.server_").count() == 4
    assert EnvironmentSetup.objects.count() == 1


def test_the_audit_and_the_message_say_the_ticks(world: Any) -> None:
    current_key(world)
    applied(world, {"result": "done"})
    event = AuditEvent.objects.get(action="server_config.environment_set_up")
    assert (event.detail["control"], event.detail["logs"]) == ("not allowed", "not allowed")
    said = Message.objects.get(model="tenancy.environment", body__startswith="Set up")
    assert "start and stop not allowed, logs not allowed" in said.body


def test_a_requester_without_the_right_gets_no_order(world: Any) -> None:
    other = developer(world, discover_hosts="all", manage_servers="all")
    looking = look(world, other)
    end(looking, *start(looking), {"result": "ready", "text": ["x"]})
    apply = create(world, setup.APPLY, {"look": str(looking.pk)}, other)
    approve(world, apply)
    _, task = start(apply)
    assert setup.order_values(apply, task)
    PersonCapability.objects.filter(user=other, capability="manage_servers").delete()
    assert setup.order_values(apply, task) == {}


def test_a_service_of_two_clients_allows_nothing_but_takes_away(
    world: Any, monkeypatch: Any
) -> None:
    current_key(world)
    shared(world, monkeypatch)
    with pytest.raises(ValidationError) as said:
        look(world)
    assert said.value.messages == [checks.TWO_CLIENTS]
    row(world)
    assert look(world, action="remove").pk
    given = choices(world, "change_server_setup")[FIRST]
    assert given["reason"] == "" and given["ready"]
    assert {(p["reason"], len(p["databases"])) for p in given["parts"]} == {(checks.TWO_CLIENTS, 0)}


def test_a_database_that_nobody_adopted_is_neither_offered_nor_set_up(world: Any) -> None:
    current_key(world)
    Resource.objects.filter(pk=database(world)).update(state="discovered")
    assert choices(world)[FIRST]["parts"][0]["databases"] == []
    with pytest.raises(ValidationError):
        look(world, service=service(FIRST).pk)


def test_what_stands_for_a_gone_service_is_taken_away_by_typing(world: Any) -> None:
    current_key(world)
    row(world, unit="gone.service", database_number=41, database="old")
    url = f"/api/v1/models/tenancy.environment/{world.env.pk}/actions/change_server_setup"
    given = api_as(world.admin).post(url).json()
    assert given["services"][0]["ready"] == []
    assert given["gone"] == [
        {
            "label": "Backups of old",
            "server": world.c.host.name,
            "command": f"sudo shiso-agent job remove backup --name e{world.env.pk}-d41",
        }
    ]


def test_the_plan_says_what_the_order_does(world: Any) -> None:
    current_key(world)
    row(world)

    def rows(**changes: Any) -> dict[str, str]:
        looking = looked(world, **changes)
        apply = create(world, setup.APPLY, {"look": str(looking.pk)})
        effects = apply.plan_revisions.get().content["effects"]
        worded = setup.ACTIONS[setup.APPLY].rows
        assert worded
        return worded(effects, world.admin)[0]

    took = rows(action="remove", control=True)
    assert took["what"] == "Take away from the server"
    assert took["after"] == (
        f"Backups of acme_prod · {FIRST} · start and stop allowed, logs not allowed"
    )
