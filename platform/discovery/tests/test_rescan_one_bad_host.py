"""P3, MW-13: one host whose scan cannot be started does not stop the re-scan of the hosts after
it. The error is caught per host, recorded as an audit event `rescan.host_failed` (outcome
failed, target the host id) and the loop goes on."""

import pytest
from django.core.exceptions import ValidationError

from base.accounts.services import system_actor
from base.audit.models import AuditEvent
from discovery import rescan
from discovery.tests.test_system_actor_rescan import due_now, live_adopted_host
from fleet.operations import services
from fleet.operations.models import Operation

pytestmark = pytest.mark.django_db


def test_a_host_that_fails_does_not_block_the_hosts_after_it(monkeypatch):
    bad, good = live_adopted_host(), live_adopted_host()
    assert bad.pk < good.pk  # the loop is in id order: the bad host comes first
    real = services.create_operation

    def create(principal, **kwargs):
        if kwargs["targets"] == [{"type": "host", "id": bad.pk}]:
            raise ValidationError("this host cannot be scanned")
        return real(principal, **kwargs)

    monkeypatch.setattr(services, "create_operation", create)
    assert rescan.start_rescans(at=due_now()) == 1
    assert Operation.objects.filter(idempotency_key__startswith=f"rescan:{good.pk}:").exists()
    assert not Operation.objects.filter(idempotency_key__startswith=f"rescan:{bad.pk}:").exists()
    event = AuditEvent.objects.get(action="rescan.host_failed")
    assert event.target_id == str(bad.pk) and event.outcome == AuditEvent.Outcome.FAILED
    assert event.actor_id == system_actor().pk
