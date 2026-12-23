"""A refused takeover at /enroll is audited, with no secret in the row (market review SEC-1)."""

import uuid

import pytest

from base.accounts.models import Grant
from base.audit.models import AuditEvent
from base.tests.agents_helpers import MACHINE_ID
from base.tests.authority_helpers import world as world  # noqa: F401  (the fixture)
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tracking import track

from .agents_helpers import make_agent, make_host
from .test_enrolment_takeover import EVIL_MACHINE, issue, redeem, server_adder

pytestmark = pytest.mark.django_db


def test_a_refused_takeover_leaves_a_denied_audit_row_without_the_token(world):
    adder = server_adder(world)
    host = make_host()
    raw = issue(api_as(adder), host.pk).json()["token"]
    make_agent(host=host)
    host.state, host.machine_id = "enrolled", MACHINE_ID
    host.save()
    track(host, None)

    assert redeem(raw)[0].status_code == 401
    event = AuditEvent.objects.get(action="agent.enrollment_refused")
    assert event.outcome == AuditEvent.Outcome.DENIED and event.actor_id == adder.pk
    assert event.target_id == str(host.pk)
    assert event.detail["machine_id"] == EVIL_MACHINE
    assert raw not in str(event.detail)


def test_a_token_whose_administrator_was_demoted_cannot_replace_the_agent(world):
    admin = make_admin(f"adm{uuid.uuid4().hex[:6]}")
    agent, _ = make_agent()
    raw = issue(api_as(admin), agent.host_id).json()["token"]
    Grant.objects.filter(user=admin).delete()

    assert redeem(raw, machine_id=MACHINE_ID)[0].status_code == 401
    agent.refresh_from_db()
    assert agent.revoked_at is None
    assert AuditEvent.objects.filter(action="agent.enrollment_refused", actor_id=admin.pk).exists()


def test_a_refused_token_is_spent_so_a_second_attempt_writes_no_second_row(world):
    host = make_host()
    raw = issue(api_as(server_adder(world)), host.pk).json()["token"]
    make_agent(host=host)
    host.state, host.machine_id = "enrolled", MACHINE_ID
    host.save()
    track(host, None)

    assert redeem(raw)[0].status_code == 401
    again, _ = redeem(raw)
    assert again.status_code == 401
    assert AuditEvent.objects.filter(action="agent.enrollment_refused").count() == 1
