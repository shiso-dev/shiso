"""A scheduled re-scan is an operation of the system actor whose key starts with `rescan:`."""

from datetime import timedelta

import pytest
from django.utils import timezone

from base.tests.authority_helpers import make_user
from base.tests.invitations_grants_helpers import make_admin
from discovery import rescan
from discovery.retention import prune_rescans
from discovery.tests.test_system_actor_rescan import due_now, live_adopted_host
from fleet.agents.models import AgentTask, AgentTaskResult
from fleet.operations import services
from fleet.operations.models import Operation, PlanRevision
from fleet.operations.retention import prune_operations

pytestmark = pytest.mark.django_db


def scan(person, host, key: str, age: int) -> Operation:
    operation, _ = services.create_operation(
        person, action_type="host.discover", action_version=1, arguments={},
        targets=[{"type": "host", "id": host.pk}], idempotency_key=key,
    )  # fmt: skip
    when = timezone.now() - timedelta(days=age)
    Operation.objects.filter(pk=operation.pk).update(
        state="succeeded", created_at=when, updated_at=when
    )
    PlanRevision.objects.filter(operation=operation).update(created_at=when)
    return operation


def test_a_persons_operation_keeps_the_long_period_whatever_its_key():
    host = live_adopted_host()
    young = scan(make_admin("one"), host, "rescan:1:1", 100)
    old = scan(make_admin("two"), host, "rescan:1:1", 460)

    prune_rescans(30)
    assert Operation.objects.filter(pk__in=[young.pk, old.pk]).count() == 2
    prune_operations(455)
    assert list(Operation.objects.filter(pk__in=[young.pk, old.pk])) == [young]


def test_a_persons_operation_does_not_stand_in_for_the_scheduled_rescan():
    host = live_adopted_host()
    slot = int(due_now().timestamp()) // rescan.slot_seconds()
    scan(make_admin("one"), host, f"rescan:{host.pk}:{slot}", 0)
    assert rescan.start_rescans(at=due_now()) == 1


def test_the_general_prune_leaves_rescans_to_their_own_period():
    live_adopted_host()
    assert rescan.start_rescans(at=due_now()) == 1
    when = timezone.now() - timedelta(days=460)
    rows = Operation.objects.filter(idempotency_key__startswith="rescan:")
    rows.update(state="succeeded", created_at=when, updated_at=when)
    PlanRevision.objects.filter(operation__in=rows).update(created_at=when)

    prune_operations(455)
    assert rows.count() == 1
    prune_rescans(30)
    assert rows.count() == 0


def test_an_operation_with_a_young_result_is_kept():
    from discovery.tests.test_prune_rescans import history

    host = live_adopted_host()
    operation, _ = history(host, key="kept", age=460)
    when = timezone.now() - timedelta(days=460)
    Operation.objects.filter(pk=operation.pk).update(created_at=when, principal=make_user("p"))
    PlanRevision.objects.filter(operation=operation).update(created_at=when)
    results = AgentTaskResult.objects.filter(task__in=AgentTask.objects.filter(operation=operation))
    results.update(received_at=timezone.now())
    prune_operations(455)
    assert Operation.objects.filter(pk=operation.pk).exists()
    results.update(received_at=when)
    prune_operations(455)
    assert not Operation.objects.filter(pk=operation.pk).exists()
