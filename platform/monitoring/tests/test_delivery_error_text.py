"""Whatever a channel answers, its delivery row can be saved and the rows behind it are sent."""

import pytest

from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from monitoring.channels import contract
from monitoring.delivery import send_due
from monitoring.dispatch import dispatch
from monitoring.models import Delivery
from monitoring.tests.channel_helpers import (
    make_channel,
    make_incident,
    make_world,
    sample_kind_class,
)

pytestmark = pytest.mark.django_db


def test_an_error_with_a_nul_is_stored_and_does_not_stop_the_queue():
    ensure_roles()

    class Odd(sample_kind_class([])):  # type: ignore[misc]
        def send(self, message, channel, recipient):
            return contract.SendResult(ok=False, error="said x\0y")

    contract.register(Odd)
    try:
        _, _, env = make_world()
        make_admin("nul-a"), make_admin("nul-b")
        channel = make_channel("sample_chat", "Chat")
        dispatch(make_incident(env), "opened")
        send_due()
    finally:
        contract.unregister("sample_chat")
    rows = Delivery.objects.filter(channel=channel)
    assert [(row.state, row.last_error) for row in rows] == [("failed", "said x�y")] * 2
