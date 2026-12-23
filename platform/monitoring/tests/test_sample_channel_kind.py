"""M06-5 (f), decision 0158: a chat add-on is a small module that registers one kind. A kind that
exists only in this test sends through `dispatch()` with no change to core."""

from typing import Any

import pytest

from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from monitoring.tests.channel_helpers import (
    make_channel,
    make_incident,
    make_world,
    mod,
    sample_kind_class,
)

pytestmark = pytest.mark.django_db


def test_a_kind_registered_by_a_test_module_sends_through_dispatch_with_no_core_change():
    ensure_roles()
    contract = mod("channels.contract")
    sent: list[Any] = []
    contract.register(sample_kind_class(sent))
    try:
        _, _, env = make_world()
        make_admin("sample-kind-admin")
        make_channel("sample_chat", "Team chat")
        incident = make_incident(env)

        mod("dispatch").dispatch(incident, "opened")
        assert sent == []  # dispatch only queues
        mod("delivery").send_due()
    finally:
        contract.unregister("sample_chat")
    assert len(sent) == 1
    message, channel, _recipient = sent[0]
    assert (message.kind, message.severity, message.incident_id) == (
        "opened",
        "critical",
        str(incident.pk),
    )
    assert channel.name == "Team chat"
