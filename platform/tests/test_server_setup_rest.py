"""The two ticks in SHISO's own record and words, and that nobody can approve a set-up whose text
they cannot read."""

from typing import Any

import pytest
from django.core.exceptions import PermissionDenied
from django.db import transaction

from base.accounts.models import Grant, PersonCapability, Role, User
from base.accounts.services import create_service_account
from base.audit.models import AuditEvent
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.tests.mfa_helpers import add_totp
from fleet.agents.models import Agent
from fleet.operations.models import Operation
from mail.models import Message
from server_config import checks, setup, state
from server_config import services as server_config
from server_config.models import EnvironmentSetup
from tests.test_server_setup import (
    NEIGHBOUR,
    applied,
    approve,
    create,
    developer,
    end,
    look,
    looked,
    read,
    start,
    world,
)

pytestmark = pytest.mark.django_db
__all__ = ["world"]


def test_taking_one_part_away_records_the_ticks_of_what_stays(world: Any) -> None:
    applied(world, {"result": "done"})
    EnvironmentSetup.objects.update(control=True, read_logs=True)
    EnvironmentSetup.objects.create(
        environment=world.env, host=world.c.host, part="restoretest", set_up=True,
        control=True, read_logs=True,
    )  # fmt: skip
    order = {
        "part": "restoretest", "action": "remove", "control": True, "logs": False,
        "unit": "odoo18.service",
    }  # fmt: skip
    step = {"args": {"environment": world.env.pk}, "order": order, "host_id": world.c.host.pk}
    state.remember(step, {"result": "done", "others": None})
    left = EnvironmentSetup.objects.get()
    assert (left.part, left.control, left.read_logs) == ("backup", True, False)


@pytest.mark.parametrize("action", ["allow", "remove"])
def test_changing_the_ticks_is_told_as_that(world: Any, action: str) -> None:
    control = action == "allow"
    operation = looked(world, part="service", action=action, control=control, database=None)
    apply = create(world, setup.APPLY, {"look": str(operation.pk)})
    approve(world, apply)
    end(apply, *start(apply), {"result": "done"})
    said = "allowed" if control else "not allowed"
    told = Message.objects.filter(
        model="tenancy.environment", record_id=str(world.env.pk), body__contains="the server"
    )
    assert [m.body for m in told] == [
        f"Changed on the server: start and stop {said}, logs not allowed."
    ]
    event = AuditEvent.objects.get(action="server_config.environment_set_up")
    assert event.detail["part"] == "service"


def approves(world: Any, operation: Operation, user: User) -> bool:
    """Whether the real approval goes through for this person; nothing of it is kept."""
    with transaction.atomic():
        try:
            approve(world, operation, user)
        except PermissionDenied:
            return False
        finally:
            transaction.set_rollback(True)
    return True


def test_who_may_approve_reads_the_text_and_who_cannot_gets_nothing(world: Any) -> None:
    looking = look(world)
    looking = end(looking, *start(looking), {"result": "ready", "text": [NEIGHBOUR]})
    apply = create(world, setup.APPLY, {"look": str(looking.pk)})
    # one with a client's grant alone, and one who also holds the permissions over all servers
    # (to see them and to manage them)
    managing = make_user("manager")
    Grant.objects.create(user=managing, role=Role.objects.get(key="developer"), client=world.c.a)
    for capability in ("discover_hosts", "manage_servers"):
        PersonCapability.objects.create(user=managing, capability=capability, level="all")
    add_totp(managing)
    # an administrator holds every permission, also with a personal "none" for this one
    lowered = make_admin("lowered")
    PersonCapability.objects.create(user=lowered, capability="manage_servers", level="none")
    people = [
        lowered,
        world.admin,
        developer(world),
        managing,
        create_service_account(world.admin, world.admin, "bot"),
    ]
    # may approve, reads the text
    expected = [(True, True), (True, True), (False, False), (False, True), (False, False)]
    found = {}
    for user in people:
        may, response = approves(world, apply, user), read(apply, user)
        found[user.pk] = (may, response.status_code == 200)
    assert [found[user.pk] for user in people] == expected
    approve(world, apply)
    apply = end(apply, *start(apply), {"result": "refused", "reason": f"role of {NEIGHBOUR}"})
    for user in people:
        if found[user.pk][1]:
            continue
        for operation in (looking, apply):
            assert read(operation, user).status_code == 404
            detail = api_as(user).get(f"/api/v1/models/operations.operation/{operation.pk}")
            assert NEIGHBOUR not in detail.content.decode()
        page = api_as(user).get(f"/api/v1/models/tenancy.environment/{world.env.pk}")
        assert NEIGHBOUR not in page.content.decode()


def test_several_odoo_services_leave_the_button_grey_with_the_reason(
    world: Any, monkeypatch: Any
) -> None:
    Agent.objects.filter(pk=world.agent.pk).update(server_keys=[server_config.public_key()])
    monkeypatch.setattr(checks, "odoo_of", lambda environment: checks.Odoo(None, checks.SEVERAL))
    page = api_as(world.admin).get(f"/api/v1/models/tenancy.environment/{world.env.pk}").json()
    button = page["actions"]["set_up_server"]
    assert not button["allowed"] and button["reason"] == checks.SEVERAL
    assert "deploy" not in checks.SEVERAL


@pytest.mark.parametrize("sees", [False, True])
def test_the_button_is_grey_for_who_may_not_see_what_a_server_answers(
    world: Any, sees: bool
) -> None:
    Agent.objects.filter(pk=world.agent.pk).update(server_keys=[server_config.public_key()])
    levels = {"manage_servers": "all", **({"discover_hosts": "all"} if sees else {})}
    person = developer(world, **levels)
    url = f"/api/v1/models/tenancy.environment/{world.env.pk}"
    button = api_as(person).get(url).json()["actions"]["set_up_server"]
    assert button["allowed"] is sees
    if not sees:
        assert button["reason"] == state.NOT_SEEN and "hidden" not in button
        assert api_as(person).post(f"{url}/actions/set_up_server").status_code == 409
