"""Helpers moved out of test_read_operations.py (MOD1 part 4b)."""

import pytest
from django.conf import settings

from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import make_admin
from base.tracking import track
from fleet.agents.models import AgentTaskResult
from fleet.operations import services
from fleet.operations.models import Approval

from .agents_helpers import make_agent, make_task


@pytest.fixture
def read_operation(world):
    admin = make_admin("read-admin")
    admin.first_name, admin.last_name = "Requesting", "Person"
    admin.save()
    track(admin, None)
    operation, _ = services.create_operation(
        admin,
        action_type="noop.echo",
        action_version=1,
        targets=[{"type": "environment", "id": world.envs["A1-stg"].pk}],
        arguments={"message": "hello"},
        idempotency_key="read-model",
    )
    operation.result = {"message": settings.SECRET_KEY, "token": "never-return-this"}
    operation.save()
    agent, _ = make_agent()
    task = make_task(agent, operation=operation, args={"password": "raw-args"})
    AgentTaskResult.objects.create(
        task=task, state="succeeded", output={}, journal_seq=1, fence="not_applicable"
    )
    Approval.objects.create(
        operation=operation,
        plan_revision=operation.plan_revisions.get(),
        plan_digest="x",
        approver=admin,
    )
    return admin, operation, task
