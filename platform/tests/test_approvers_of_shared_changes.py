"""Who approves a shared change needs the right over its target and over every environment the plan
names, for as long as the approval counts."""

import pytest

from base.accounts.models import Grant
from base.tests.invitations_grants_helpers import api_as
from fleet.operations import approvals
from workflows import activities

from .shared_plan_helpers import URL, Shared, change, read

pytestmark = pytest.mark.django_db


@pytest.fixture
def world(monkeypatch) -> Shared:
    world = Shared(monkeypatch)
    world.action()
    world.box = [change(world.prod, world.other)]
    return world


@pytest.mark.parametrize("also", [[], ["y"]])
def test_without_the_right_over_every_named_environment_nobody_approves(world, also):
    world.box = [change(world.prod, world.other, world.third)]
    operation = world.create(world.prod)
    ann = world.person("ann", "operations", world.a, *[getattr(world, c) for c in also])
    assert read(ann, operation)["actions"]["approve"]["allowed"] is False
    response = world.approve(ann, operation)
    assert response.status_code == 403, response.content
    assert "zulu" not in response.content.decode().lower()
    assert str(world.other.pk) not in response.content.decode()
    assert not operation.approvals.exists()


def test_with_the_right_over_the_target_and_the_named_environment_he_approves(world):
    operation = world.create(world.prod)
    bob = world.person("bob", "operations", world.a, world.z)
    assert world.approve(bob, operation).status_code == 200
    assert approvals.approval_is_valid(operation.approvals.get())


def test_the_approval_ends_when_the_right_over_a_named_environment_is_lost(world):
    operation = world.create(world.prod)
    bob = world.person("bob", "operations", world.a, world.z)
    assert world.approve(bob, operation).status_code == 200
    Grant.objects.filter(user=bob, client=world.z).delete()
    approval = operation.approvals.get()
    assert approvals.approval_is_valid(approval) is False
    assert read(world.boss, operation)["approvals"][0]["valid"] is False
    assert activities.begin_execution(str(operation.pk), approval.pk, 1) != ""


def test_a_version_that_is_no_longer_shared_is_approved_with_the_target_alone(world):
    operation = world.create(world.prod)
    ann = world.person("ann", "operations", world.a)
    assert world.approve(ann, operation).status_code == 403
    world.box = [change(world.prod)]
    assert approvals.revise_plan(world.boss, operation, {}).number == 2
    assert world.approve(ann, operation, 2).status_code == 200
    assert approvals.approval_is_valid(operation.approvals.get())


def test_the_requester_can_cancel_a_shared_change_that_nobody_approves(world):
    operation = world.create(world.prod)
    response = api_as(world.boss).post(
        f"{URL}{operation.pk}/actions/cancel",
        {"reason": "no one"},
        format="json",
        HTTP_IDEMPOTENCY_KEY="cancel",
    )
    assert response.status_code == 200, response.content
