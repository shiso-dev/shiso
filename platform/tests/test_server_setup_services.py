"""An environment with several Odoo services: a set-up is for the one that is chosen."""

from typing import Any

import pytest
from django.core.exceptions import ValidationError

from base.audit.models import AuditEvent
from base.tenancy.models import Environment
from base.tests.invitations_grants_helpers import api_as
from discovery.models import Resource
from fleet.agents.models import Agent
from mail.models import Message
from server_config import checks, setup
from server_config import services as server_config
from server_config.models import EnvironmentSetup
from tests.deploy_check_helpers import OTHER_DATABASE, OTHER_SERVICE
from tests.test_server_setup import (
    applied,
    approve,
    create,
    end,
    look,
    looked,
    read,
    start,
    world,
)

pytestmark = pytest.mark.django_db
__all__ = ["world"]
FIRST = "odoo18.service"


def service(name: str) -> Resource:
    return Resource.objects.get(kind="runtime", name=name)


def second_service(world: Any) -> None:
    """The other Odoo of the server now serves a database of this environment. Its other databases
    are in a second environment of the same client: one client, so it may be set up."""
    also = Environment.objects.create(
        project=world.env.project, client=world.env.client, name="e-a-second", kind="staging"
    )
    Resource.objects.filter(kind="database", name__in=("acme_main", "acme_staging")).update(
        environment=also
    )
    Resource.objects.filter(kind="database", name=OTHER_DATABASE).update(environment=world.env)
    Agent.objects.filter(pk=world.agent.pk).update(server_keys=[server_config.public_key()])


def page(world: Any) -> dict[str, Any]:
    url = f"/api/v1/models/tenancy.environment/{world.env.pk}"
    return dict(api_as(world.admin).get(url).json())


def choices(world: Any, verb: str = "set_up_server") -> dict[str, Any]:
    url = f"/api/v1/models/tenancy.environment/{world.env.pk}/actions/{verb}"
    given = api_as(world.admin).post(url)
    assert given.status_code == 200, given.content
    return {s["unit"]: s for s in given.json()["services"]}


def refused(world: Any, **changes: Any) -> str:
    with pytest.raises(ValidationError) as said:
        look(world, **changes)
    return " ".join(said.value.messages)


def test_a_single_service_needs_no_choice(world: Any) -> None:
    second = service(OTHER_SERVICE).pk
    Agent.objects.filter(pk=world.agent.pk).update(server_keys=[server_config.public_key()])
    assert list(choices(world)) == [FIRST]
    assert look(world).pk
    assert refused(world, service=second) == setup.UNKNOWN_SERVICE


def test_several_services_offer_the_button_and_each_its_own_databases(world: Any) -> None:
    second_service(world)
    assert page(world)["actions"]["set_up_server"]["allowed"]
    given = choices(world)
    assert set(given) == {FIRST, OTHER_SERVICE}
    names = {
        unit: [d["name"] for part in one["parts"] for d in part["databases"]]
        for unit, one in given.items()
    }
    assert names == {FIRST: ["acme_prod"], OTHER_SERVICE: [OTHER_DATABASE]}


def test_the_service_has_to_be_named_and_be_one_of_this_environment(world: Any) -> None:
    foreign = service(OTHER_SERVICE).pk
    assert refused(world, service=foreign) == setup.UNKNOWN_SERVICE
    assert refused(world, service=999_999) == setup.UNKNOWN_SERVICE
    second_service(world)
    assert refused(world) == setup.CHOOSE_SERVICE
    # the chosen service serves the database that is asked for, or nothing is planned
    assert refused(world, service=foreign) == "Choose a database that this Odoo service serves."


def test_the_order_and_the_record_name_the_chosen_service(world: Any) -> None:
    second_service(world)
    database = Resource.objects.get(kind="database", name=OTHER_DATABASE).pk
    chosen = {"service": service(OTHER_SERVICE).pk, "database": database}
    looking = looked(world, **chosen)
    apply = create(world, setup.APPLY, {"look": str(looking.pk)})
    approve(world, apply)
    end(apply, *start(apply), {"result": "done"})
    assert apply.plan_revisions.get().content["effects"][0]["order"]["unit"] == OTHER_SERVICE
    assert EnvironmentSetup.objects.get().unit == OTHER_SERVICE
    event = AuditEvent.objects.get(action="server_config.environment_set_up")
    assert event.detail["service"] == OTHER_SERVICE
    said = Message.objects.get(record_id=str(world.env.pk), body__startswith="Set up")
    assert OTHER_SERVICE in said.body
    assert read(apply, world.admin).json()["service"] == OTHER_SERVICE
    assert page(world)["server_setup"] == f"Ready: backups for {OTHER_SERVICE}"


def test_a_service_added_later_changes_nothing_silently(world: Any) -> None:
    Agent.objects.filter(pk=world.agent.pk).update(server_keys=[server_config.public_key()])
    applied(world, {"result": "done"})
    before = list(EnvironmentSetup.objects.values())
    second_service(world)
    assert list(EnvironmentSetup.objects.values()) == before
    assert page(world)["server_setup"] == f"Ready: backups for {FIRST}"
    given = choices(world, "change_server_setup")
    assert [r["part"] for r in given[FIRST]["ready"]] == ["backup"]
    assert given[OTHER_SERVICE]["ready"] == []


def test_a_service_that_two_clients_share_is_refused(world: Any) -> None:
    Resource.objects.filter(kind="database", name=OTHER_DATABASE).update(environment=world.env)
    Agent.objects.filter(pk=world.agent.pk).update(server_keys=[server_config.public_key()])
    database = Resource.objects.get(kind="database", name=OTHER_DATABASE).pk
    said = refused(world, service=service(OTHER_SERVICE).pk, database=database)
    assert said == checks.TWO_CLIENTS


def test_the_ticks_of_one_service_leave_the_others(world: Any) -> None:
    second_service(world)
    EnvironmentSetup.objects.create(
        environment=world.env, host=world.c.host, unit=FIRST, part="backup",
        database_number=1, set_up=True, control=True, read_logs=True,
    )  # fmt: skip
    database = Resource.objects.get(kind="database", name=OTHER_DATABASE).pk
    chosen = {"service": service(OTHER_SERVICE).pk, "database": database}
    looking = looked(world, **chosen)
    apply = create(world, setup.APPLY, {"look": str(looking.pk)})
    approve(world, apply)
    end(apply, *start(apply), {"result": "done"})
    ticks = {r.unit: (r.control, r.read_logs) for r in EnvironmentSetup.objects.all()}
    assert ticks == {FIRST: (True, True), OTHER_SERVICE: (False, False)}


def test_a_part_that_needs_one_service_says_so(world: Any, monkeypatch: Any) -> None:
    alone = setup.Part(
        frozenset(), lambda *a: (None, []), label="Deploys", word="deploys", one_service=True
    )
    monkeypatch.setitem(setup.PARTS, "deploy", alone)
    second_service(world)
    reasons = {p["key"]: p["reason"] for p in choices(world)[FIRST]["parts"]}
    assert reasons == {"backup": "", "deploy": checks.SEVERAL}
    assert refused(world, part="deploy", database=None, service=service(FIRST).pk) == checks.SEVERAL
