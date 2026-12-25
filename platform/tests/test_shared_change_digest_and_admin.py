"""A plan digest is a hash over the numbers of the environments it reaches, so a reader who does not
get them gets no digest. And an approval of something nobody can place lasts as long as its approver
is an administrator."""

import pytest

from base.accounts.models import Grant
from fleet.operations import approvals

from .shared_plan_helpers import Shared, change, read

pytestmark = pytest.mark.django_db


@pytest.fixture
def world(monkeypatch) -> Shared:
    world = Shared(monkeypatch)
    world.action()
    return world


def test_the_digest_is_for_who_sees_every_environment_of_the_plan(world):
    world.box = [change(world.stg, world.other)]
    rita = world.person("rita", "developer", world.a)
    operation = world.create(world.stg, rita)
    assert read(world.boss, operation)["plan_identifiers"]["digest"]
    for key in ("plan_identifiers", "latest_plan"):
        assert read(rita, operation)[key]["digest"] == ""


def test_the_approval_of_the_unassigned_ends_with_the_administrator_role(world):
    world.box = [change(world.prod, unassigned=True)]
    operation = world.create(world.prod)
    ann = world.person("ann", "operations", world.a)
    Grant.objects.create(user=ann, role=world.boss.grants.get().role)
    assert world.approve(ann, operation).status_code == 200
    approval = operation.approvals.get()
    assert approvals.approval_is_valid(approval)
    Grant.objects.filter(user=ann, client=None).delete()
    assert approvals.approval_is_valid(approval) is False
