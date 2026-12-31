"""A scan can never be cancelled, and says so by its own name, whatever its state."""

from typing import Any

import pytest

from base.accounts import action_reasons as reasons
from base.tests.invitations_grants_helpers import api_as
from discovery.tests.test_scan_running import admin_user, post
from fleet.operations.models import Operation
from fleet.tests.agents_helpers import make_host
from fleet.tests.operations_helpers import set_state

pytestmark = pytest.mark.django_db
S = Operation.State
URL = "/api/v1/models/operations.operation/"


@pytest.mark.parametrize("state", [S.REQUESTED, S.QUEUED, S.RUNNING, S.SUCCEEDED, S.FAILED])
def test_a_scan_never_can_be_cancelled_and_says_so(state):
    admin = admin_user()
    answer = post(admin, make_host("scanned", enrolled=True))
    assert answer.status_code == 200, answer.content
    operation = Operation.objects.get(action_type="host.discover")
    set_state(Operation.objects.filter(pk=operation.pk), state)
    offered: Any = api_as(admin).get(f"{URL}{operation.pk}").json()["actions"]
    assert offered["cancel"]["reason"] == "A scan cannot be cancelled."
    assert offered["cancel"]["reason"] != reasons.CANCEL_STATE
