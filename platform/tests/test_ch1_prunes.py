"""CH1b: the real retention prunes delete the history in bulk, not one query per row."""

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from base.tests.authority_helpers import world as world  # noqa: F401  (the fixture)
from base.tests.invitations_grants_helpers import make_admin
from fleet.operations import services
from fleet.operations.models import Operation
from fleet.operations.retention import prune_operations
from fleet.tests.agents_helpers import make_operation
from mail.models import Message, TrackingValue
from monitoring.models import Incident
from monitoring.retention import prune_incidents
from monitoring.tests.alerts_helpers import make_incident

pytestmark = pytest.mark.django_db
OLD = timezone.now() - timedelta(days=1000)


def test_pruning_operations_deletes_their_history_in_a_fixed_number_of_queries():
    # Only the chatter's queries are counted: the stored computed fields of an operation
    # (base.inheritance) run their own handlers per row, which is not this module's.
    def run(count: int) -> int:
        ids = [make_operation().pk for _ in range(count)]
        Message.objects.bulk_create(  # what people post on an operation goes with it
            Message(model="operations.operation", record_id=str(pk), kind="note", body="n")
            for pk in ids
        )
        Operation.objects.filter(pk__in=ids).update(
            state="succeeded", created_at=OLD, updated_at=OLD
        )
        assert Message.objects.filter(model="operations.operation", record_id__in=map(str, ids))
        with CaptureQueriesContext(connection) as queries:
            prune_operations(455)
        assert not Message.objects.filter(model="operations.operation", record_id__in=map(str, ids))
        return sum('"mail_' in q["sql"] for q in queries.captured_queries)

    assert run(2) == run(20)


def test_pruning_incidents_deletes_their_history_in_a_fixed_number_of_queries():
    def run(count: int) -> int:
        ids = [make_incident(state="recovered").pk for _ in range(count)]
        Incident.objects.filter(pk__in=ids).update(last_seen_at=OLD)
        assert Message.objects.filter(model="monitoring.incident", record_id__in=map(str, ids))
        with CaptureQueriesContext(connection) as queries:
            prune_incidents(30)
        assert not Message.objects.filter(model="monitoring.incident", record_id__in=map(str, ids))
        return len(queries)

    assert run(2) == run(20)


def test_an_operation_writes_no_chatter_row_of_its_own_while_it_moves_through_its_states(world):
    # An operation keeps its own step history (decision 15 amendment): only people post on it.
    operation, _ = services.create_operation(
        make_admin("boss"), action_type="noop.echo", action_version=1,
        arguments={"message": "x"}, idempotency_key="zero-rows",
        targets=[{"type": "environment", "id": world.envs["A1-stg"].pk}],
    )  # fmt: skip
    for state in ("planning", "queued", "running", "verifying", "succeeded"):
        operation = services.transition(operation, state)
    assert operation.state == "succeeded"
    assert not Message.objects.filter(model="operations.operation").exists()
    assert not TrackingValue.objects.filter(message__model="operations.operation").exists()
