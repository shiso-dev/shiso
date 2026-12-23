"""P-RET, decisions 0176 points 4 and 12, 0178 point 3.

- D16: a drift proposal that is accepted or rejected lets go of its scan, so the scan is pruned on
  the normal schedule; an open proposal still holds it.
- Settled proposals are themselves deleted after `fleet.operation_retention_days`.
- MW-04 / Q4(a): the audit rows of a pruned re-scan go with it.
- A rows-per-day budget for what one host's schedule writes (0176 point 4, a gate under 0150)."""

from datetime import timedelta

import pytest
from django.apps import apps
from django.core.management import call_command
from django.utils import timezone

from base import scheduling
from base.accounts.services import system_actor
from base.audit.models import AuditEvent
from base.configuration.values import settings_value
from discovery import rescan
from discovery.models import DriftProposal
from discovery.retention import prune_rescans
from discovery.tests.test_prune_rescans import history, resource
from discovery.tests.test_system_actor_rescan import due_now, live_adopted_host
from fleet.operations.models import Operation
from fleet.tests.agents_helpers import make_agent

pytestmark = pytest.mark.django_db
SETTLED = [DriftProposal.State.ACCEPTED, DriftProposal.State.REJECTED]


@pytest.fixture
def host():
    return make_agent()[0].host


def proposal(host, scan, state, *, resolved_days_ago: float = 1) -> DriftProposal:
    # the resource points at its own, recent scan: only the proposal holds `scan`
    other = history(host, age=1)[1]
    res = resource(host, first=other, last=other, name=f"svc{DriftProposal.objects.count()}")
    settled = state != DriftProposal.State.OPEN
    return DriftProposal.objects.create(
        resource=res,
        scan=scan,
        changes={"port": {"from": 1, "to": 2}},
        state=state,
        resolved_at=timezone.now() - timedelta(days=resolved_days_ago) if settled else None,
    )


# ---- D16 ----


@pytest.mark.parametrize("state", SETTLED)
def test_a_settled_proposal_lets_go_of_its_scan_and_keeps_its_summary(host, state):
    op, scan = history(host)
    kept = proposal(host, scan, state)

    prune_rescans(30)

    assert not Operation.objects.filter(pk=op.pk).exists()
    kept.refresh_from_db()
    assert kept.scan_id is None
    assert kept.changes == {"port": {"from": 1, "to": 2}} and kept.state == state


def test_an_open_proposal_still_holds_its_scan(host):
    op, scan = history(host)
    open_one = proposal(host, scan, DriftProposal.State.OPEN)

    prune_rescans(30)

    assert Operation.objects.filter(pk=op.pk).exists()
    open_one.refresh_from_db()
    assert open_one.scan_id == scan.pk


def test_one_open_proposal_among_settled_ones_keeps_the_scan(host):
    op, scan = history(host)
    for state in (*SETTLED, DriftProposal.State.OPEN):
        proposal(host, scan, state)
    prune_rescans(30)
    assert Operation.objects.filter(pk=op.pk).exists()


# ---- 0178 point 3: settled proposals are deleted after the operation retention ----


def test_a_settled_proposal_is_deleted_after_the_operation_retention_and_an_open_one_never(host):
    days = int(settings_value("fleet.operation_retention_days"))
    _, scan = history(host, age=1)
    old = proposal(host, scan, DriftProposal.State.ACCEPTED, resolved_days_ago=days + 1)
    young = proposal(host, scan, DriftProposal.State.REJECTED, resolved_days_ago=days - 1)
    open_old = proposal(host, scan, DriftProposal.State.OPEN)
    DriftProposal.objects.filter(pk=open_old.pk).update(
        created_at=timezone.now() - timedelta(days=days + 100)
    )

    call_command("prune", "prune_drift_proposals", "--dry-run")
    assert DriftProposal.objects.filter(pk=old.pk).exists()
    assert not AuditEvent.objects.filter(action__startswith="retention.").exists()

    call_command("prune", "prune_drift_proposals")

    assert not DriftProposal.objects.filter(pk=old.pk).exists()
    assert DriftProposal.objects.filter(pk__in=[young.pk, open_old.pk]).count() == 2
    assert AuditEvent.objects.get(action__startswith="retention.").actor == system_actor()


def test_the_proposal_prune_is_scheduled_by_discovery():
    jobs = {j.command: j for j in scheduling.prune_jobs()}
    assert jobs["prune_drift_proposals"].owner_module == "discovery"


# ---- MW-04: a re-scan's audit rows go with it ----


def audit_rows_of(op: Operation, scan) -> list[AuditEvent]:
    return [
        AuditEvent.objects.create(
            actor=system_actor(), action=action, target_type=label, target_id=str(pk)
        )
        for action, label, pk in (
            ("operation.created", op._meta.label_lower, op.pk),
            ("operation.succeeded", op._meta.label_lower, op.pk),
            ("discovery.scan_recorded", scan._meta.label_lower, scan.pk),
        )
    ]


def test_the_audit_rows_of_a_pruned_rescan_go_with_it_and_other_rows_stay(host):
    op, scan = history(host)
    mine = audit_rows_of(op, scan)
    manual_op, manual_scan = history(host, key="manual-scan-1", age=40)
    manual = audit_rows_of(manual_op, manual_scan)
    unrelated = AuditEvent.objects.create(
        actor=system_actor(), action="host.created", target_type="agents.host", target_id="1"
    )

    prune_rescans(30)

    assert not AuditEvent.objects.filter(pk__in=[a.pk for a in mine]).exists()
    assert AuditEvent.objects.filter(pk__in=[a.pk for a in manual]).count() == 3
    assert AuditEvent.objects.filter(pk=unrelated.pk).exists()
    assert AuditEvent.objects.get(action="retention.rescans_pruned")  # its own record stays


def test_dry_run_leaves_the_rescans_audit_rows(host):
    op, scan = history(host)
    mine = audit_rows_of(op, scan)
    prune_rescans(30, dry_run=True)
    assert AuditEvent.objects.filter(pk__in=[a.pk for a in mine]).count() == 3


def test_a_held_rescan_keeps_its_audit_rows(host):
    op, scan = history(host)
    resource(host, first=scan, last=scan)
    mine = audit_rows_of(op, scan)
    prune_rescans(30)
    assert AuditEvent.objects.filter(pk__in=[a.pk for a in mine]).count() == 3


# ---- the rows-per-day budget (0176 point 4) ----

# Rows one host's schedules may add in one day, per table. A table that gains rows and has no
# figure here fails the test, so a new schedule cannot add a row a day without someone writing a
# number next to it. Measured over one re-scan slot and scaled to the day.
BUDGET_PER_HOST_DAY = {
    "audit_auditevent": 200,  # about 2 a re-scan (0176 point 4: 192 a day)
    "operations_operation": 100,
    "operations_operationtarget": 100,
    "operations_planrevision": 100,
    "operations_outboxevent": 100,
}


def row_counts() -> dict[str, int]:
    return {
        m._meta.db_table: m._default_manager.count()
        for m in apps.get_models()
        if m._meta.db_table != "django_session"
    }


def test_one_hosts_rescans_stay_inside_the_daily_row_budget():
    live_adopted_host()
    before = row_counts()
    assert rescan.start_rescans(at=due_now()) == 1
    after = row_counts()

    slots_per_day = 86400 // rescan.slot_seconds()
    grown = {t: (after[t] - before.get(t, 0)) * slots_per_day for t in after}
    grown = {t: n for t, n in grown.items() if n > 0}
    over = {t: n for t, n in grown.items() if n > BUDGET_PER_HOST_DAY.get(t, 0)}
    assert over == {}, f"rows a day for one host, over budget or with none declared: {over}"
