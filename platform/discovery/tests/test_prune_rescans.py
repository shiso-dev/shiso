"""Decision 0059: `prune_rescans` removes old, finished, scheduled re-scans and everything under
them, and nothing the inventory or an operator still needs. Database only (no Temporal, no agent);
the runtime role's append-only rule is checked on the real database like the other role tests."""

import os
from datetime import timedelta
from io import StringIO

import psycopg
import pytest
from django.apps import apps
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from base.accounts.services import system_actor
from base.audit.models import AuditEvent
from base.tests.db_roles_helpers import _manage
from discovery.models import DriftProposal, Relation, Resource, Scan
from discovery.retention import prune_rescans
from fleet.agents.models import Agent, AgentTask, AgentTaskResult, Host
from fleet.operations.models import (
    Approval,
    Operation,
    OperationTarget,
    OutboxEvent,
    PlanRevision,
    ResourceLease,
)
from fleet.tests.agents_helpers import make_agent, make_operation, make_task

OLD = 40  # days; the default retention is 30
CHILDREN = (AgentTaskResult, AgentTask, ResourceLease, OutboxEvent, PlanRevision, OperationTarget)


def history(host: Host, *, key: str | None = None, state: str = "succeeded", age: int = OLD):
    """One finished scan with a row in every table that hangs off an operation."""
    op = make_operation()
    when = timezone.now() - timedelta(days=age)
    key = key or f"rescan:{host.pk}:{op.pk}"
    Operation.objects.filter(pk=op.pk).update(
        idempotency_key=key,
        principal=system_actor() if key.startswith("rescan:") else op.principal,
        state=state,
        created_at=when,
        updated_at=when,
    )
    scan = Scan.objects.create(operation=op, host=host, state="succeeded")
    agent = Agent.objects.filter(host=host).first() or make_agent(host=host)[0]
    task = make_task(agent, operation=op)
    for seq, task_state in enumerate(("accepted", "succeeded")):
        AgentTaskResult.objects.create(
            task=task, state=task_state, journal_seq=seq, fence="not_applicable"
        )
    AgentTaskResult.objects.filter(task=task).update(received_at=when)
    PlanRevision.objects.create(operation=op, number=1, content={}, digest="d")
    PlanRevision.objects.filter(operation=op).update(created_at=when)
    OutboxEvent.objects.create(kind="start_workflow", operation=op, payload={})
    OperationTarget.objects.create(operation=op, target_host=host)
    now = timezone.now()
    ResourceLease.objects.create(
        resource=f"host:{host.pk}", operation=op, generation=op.pk.int % 10**9,
        acquired_at=now, expires_at=now, released_at=now,
    )  # fmt: skip
    return op, scan


def resource(host: Host, first: Scan, last: Scan, name: str = "odoo.service") -> Resource:
    now = timezone.now()
    return Resource.objects.create(
        kind="runtime", identity=f"{host.pk}:{name}", name=name, host=host,
        first_seen=now, last_seen=now, first_scan=first, last_scan=last,
    )  # fmt: skip


def rows(op: Operation) -> int:
    return (
        sum(m.objects.filter(operation=op).count() for m in CHILDREN[2:])
        + AgentTaskResult.objects.filter(task__operation=op).count()
        + AgentTask.objects.filter(operation=op).count()
        + Scan.objects.filter(operation=op).count()
    )


pytestmark = pytest.mark.django_db


@pytest.fixture
def host() -> Host:
    return make_agent()[0].host


def test_old_finished_rescans_go_with_all_their_rows_and_one_audit_event(host):
    gone = [history(host, state=s)[0] for s in ("succeeded", "failed", "canceled")]
    assert all(rows(op) >= 7 for op in gone)  # results, task, plan, outbox, target, lease, scan

    counts = prune_rescans(30, batch_size=2)  # two batches

    assert not Operation.objects.filter(pk__in=[op.pk for op in gone]).exists()
    assert all(rows(op) == 0 for op in gone)
    assert counts["operations"] == 3 and counts["results"] == 6 and counts["scans"] == 3
    event = AuditEvent.objects.get(action="retention.rescans_pruned")
    assert event.detail["operations"] == 3 and event.detail["days"] == 30


def test_a_scan_the_inventory_still_references_is_kept_with_its_rows(host):
    one, scan_one = history(host)
    two, scan_two = history(host)
    three, scan_three = history(host)
    four, scan_four = history(host)
    five, _ = history(host)
    res = resource(host, first=scan_one, last=scan_two)
    other = resource(host, first=scan_four, last=scan_four, name="db")
    Relation.objects.create(
        kind="serves", source=res, target=other, basis="port", last_scan=scan_three
    )
    DriftProposal.objects.create(resource=res, scan=scan_four, changes={})

    prune_rescans(30)

    kept = [one, two, three, four]
    assert Operation.objects.filter(pk__in=[o.pk for o in kept]).count() == 4
    assert all(rows(o) >= 7 for o in kept)
    assert not Operation.objects.filter(pk=five.pk).exists()  # the unreferenced one goes


def test_a_manual_scan_a_recent_rescan_and_unfinished_or_held_work_are_kept(host):
    manual, _ = history(host, key="manual-scan-1")
    recent, _ = history(host, age=29)
    attention, _ = history(host, state="needs_attention")
    running, _ = history(host, state="running")
    held, _ = history(host)
    ResourceLease.objects.filter(operation=held).update(released_at=None)
    approved, _ = history(host)
    Approval.objects.create(
        operation=approved, plan_revision=approved.plan_revisions.get(),
        approver=approved.principal, plan_digest="d",
    )  # fmt: skip
    audit_before = AuditEvent.objects.count()

    counts = prune_rescans(30)

    kept = [manual, recent, attention, running, held, approved]
    assert Operation.objects.filter(pk__in=[o.pk for o in kept]).count() == 6
    assert not counts and AuditEvent.objects.count() == audit_before  # nothing done, nothing logged


def test_dry_run_counts_and_deletes_nothing(host):
    op, _ = history(host)
    assert prune_rescans(30, dry_run=True)["operations"] == 1
    assert rows(op) >= 7


def test_the_command_defaults_to_thirty_days_and_reports(host):
    history(host, age=31)
    history(host, age=29)
    out = StringIO()
    call_command("prune", "prune_rescans", "--dry-run", stdout=out)
    assert "would delete (older than 30 days): 1 operations" in out.getvalue()
    call_command("prune", "prune_rescans", "--days", "7", stdout=out)
    assert Operation.objects.filter(idempotency_key__startswith="rescan:").count() == 0
    with pytest.raises(CommandError, match="at least 1"):
        call_command("prune", "prune_rescans", "--days", "0")


def test_every_table_that_points_at_an_operation_is_handled():
    # A new foreign key to Operation would make the delete fail on PROTECT; this names it first.
    fields = Operation._meta.get_fields(include_hidden=True)  # AgentTask has related_name="+"
    related = {f.related_model for f in fields if f.auto_created and not f.concrete}
    # these let go of their operation and stay
    kept = {apps.get_model("backup", name) for name in ("Backup", "BackupCopy")}
    kept.add(apps.get_model("deploy", "Deployment"))
    assert related == {*CHILDREN[1:], Scan, Approval, *kept}


def test_the_runtime_role_still_cannot_delete_the_append_only_tables_nor_run_the_command():
    proc = _manage(
        "migrate",
        SHISO_DB_USER="shiso_migrate",
        SHISO_DB_PASSWORD=os.environ["SHISO_MIGRATE_DB_PASSWORD"],
    )
    assert proc.returncode == 0, proc.stderr
    with psycopg.connect(
        host=os.environ["SHISO_DB_HOST"],
        port=os.environ.get("SHISO_DB_PORT", "5432"),
        dbname=os.environ["SHISO_DB_NAME"],
        user="shiso_app",
        password=os.environ["SHISO_DB_PASSWORD"],
        autocommit=True,
    ) as app:
        for table in ("agents_agenttaskresult", "operations_planrevision", "audit_auditevent"):
            for sql in (f"DELETE FROM {table} WHERE false", f"TRUNCATE {table}"):
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    app.execute(sql)
    refused = _manage("prune", "prune_rescans", SHISO_DB_USER="shiso_app")
    assert refused.returncode != 0 and "SHISO_PRUNE_DB_PASSWORD" in refused.stderr
