"""What a person reads when the start of a job finds the server taken: words, no internal name."""

from datetime import timedelta

import pytest
from temporalio.exceptions import ApplicationError

from fleet.operations import leases
from fleet.tests.agents_helpers import make_operation
from workflows import activities
from workflows.tests.service_control_helpers import one_connection as one_connection

from .backup_helpers import _start, begin, take
from .test_backup_in_turn import boss as boss
from .test_backup_in_turn import pytestmark, turn
from .test_backup_in_turn import server as server
from .test_backup_in_turn import world as world

__all__ = ["pytestmark"]


def test_a_start_on_a_busy_server_says_so_in_words(server, boss):
    operation = take(boss, server.a)
    step = begin(operation)[0]
    leases.release(operation, [turn(server)])
    leases.acquire(make_operation(), [turn(server)], timedelta(hours=1))
    with pytest.raises(ApplicationError) as refused:
        activities.run_agent_task(str(operation.pk), **_start(operation, step))
    assert str(refused.value) == "Another job runs on the server."
