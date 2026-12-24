"""Scheduled and worker work is audited as the system actor, never as `actor=None` (audit packet
R3, MW-03; `None` stays for anonymous and agent requests)."""

from datetime import timedelta

import pytest
from django.utils import timezone

from base.accounts.services import system_actor
from base.audit.models import AuditEvent
from base.tests.discovery_ingest_helpers import outputs
from discovery.models import Scan
from discovery.scans import finish_scan
from fleet.agents import steps
from fleet.agents.models import AgentTask, AgentTaskResult
from fleet.operations import leases
from fleet.operations.models import Operation
from fleet.tests.agents_helpers import make_agent, make_host, make_operation, make_task
from workflows import activities

pytestmark = pytest.mark.django_db


def only(action: str) -> AuditEvent:
    return AuditEvent.objects.get(action=action)


def test_an_expired_lease_is_audited_as_the_system_actor():
    op = make_operation()
    now = timezone.now()
    leases.acquire(op, ["environment:1"], timedelta(minutes=5), now=now)
    assert leases.expire_leases(now + timedelta(minutes=6)) == 1
    assert only("lease.expired").actor_id == system_actor().pk


@pytest.mark.parametrize("reason", ["", "agent reported a failure"])
def test_a_recorded_or_failed_scan_is_audited_as_the_system_actor(reason: str):
    operation = make_operation()
    host = make_host(enrolled=True)
    Scan.objects.create(operation=operation, host=host)
    if not reason:  # a recorded scan needs a succeeded result for every discovery task
        agent, _ = make_agent(host=host)
        for n, (task_type, output) in enumerate(outputs("debian", "odoo_files-mirrored").items()):
            task = make_task(agent, type=task_type, operation=operation, step_id=f"s{n}")
            AgentTaskResult.objects.create(
                task=task, state=AgentTask.State.SUCCEEDED, output=output, journal_seq=n,
                fence=AgentTaskResult.Fence.CURRENT,
            )  # fmt: skip
    finish_scan(operation, reason)
    action = "discovery.scan_failed" if reason else "discovery.scan_recorded"
    assert AuditEvent.objects.filter(action__startswith="discovery.scan_").count() == 1
    assert only(action).actor_id == system_actor().pk


@pytest.mark.parametrize(
    ("outcome", "action"),
    [("failed", "operation.failed"), ("unsure", "operation.needs_attention")],
)
def test_a_failed_or_stuck_operation_is_audited_as_the_system_actor(outcome: str, action: str):
    operation = make_operation()
    Operation.objects.filter(pk=operation.pk).update(state="running")
    agent, _ = make_agent()
    # it changes something and was offered: `unsure` then needs attention
    make_task(agent, operation=operation, type="noop.marker", generation=1, args={"name": "x"})
    from fleet.agents.models import AgentTask

    AgentTask.objects.update(last_offered_at=timezone.now())
    getattr(activities.finish, "__wrapped__", activities.finish)(str(operation.pk), outcome, "x")
    assert only(action).actor_id == system_actor().pk


def test_a_task_flagged_by_the_platform_is_audited_as_the_system_actor():
    agent, _ = make_agent()
    steps.flag(make_task(agent), "no answer")
    assert only("agent_task.needs_attention").actor_id == system_actor().pk
