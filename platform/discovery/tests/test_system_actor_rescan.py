"""M06-0 (a), AR50: the scheduled re-scan and the rescan prune run as the system actor."""

from datetime import UTC, datetime

import pytest
from django.utils import timezone

from base.accounts.services import system_actor
from base.audit.models import AuditEvent
from base.tests.invitations_grants_helpers import make_admin
from discovery import rescan
from discovery.models import Resource, Scan
from discovery.retention import prune_rescans
from discovery.tests.test_prune_rescans import history
from fleet.agents.models import Host
from fleet.operations.models import Operation
from fleet.tests.agents_helpers import make_agent, make_operation

pytestmark = pytest.mark.django_db


def live_adopted_host() -> Host:
    host = make_agent()[0].host
    scan = Scan.objects.create(operation=make_operation(), host=host, state="succeeded")
    now = timezone.now()
    Resource.objects.create(
        kind="runtime", identity=f"{host.pk}:odoo.service", name="odoo.service", host=host,
        first_seen=now, last_seen=now, first_scan=scan, last_scan=scan,
        state=Resource.State.ADOPTED,
    )  # fmt: skip
    return host


def due_now() -> datetime:
    slot = rescan.slot_seconds()
    now = int(timezone.now().timestamp())
    return datetime.fromtimestamp(now - now % slot + slot - 1, UTC)


def test_the_rescan_runs_as_the_system_actor_even_with_a_discovering_administrator():
    make_admin("oldest")
    host = live_adopted_host()
    assert rescan.start_rescans(at=due_now()) == 1
    operation = Operation.objects.get(idempotency_key__startswith=f"rescan:{host.pk}:")
    assert operation.principal == system_actor()
    audit = AuditEvent.objects.filter(action="operation.created", actor=operation.principal)
    assert audit.exists()


def test_the_rescan_needs_no_administrator_at_all():
    live_adopted_host()
    assert rescan.start_rescans(at=due_now()) == 1


def test_the_prune_rescans_audit_names_the_system_actor():
    history(make_agent()[0].host)
    prune_rescans(30)
    assert AuditEvent.objects.get(action="retention.rescans_pruned").actor == system_actor()
