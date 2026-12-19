"""MR6 (OPS-3): the priority the dispatcher passes is one the real Temporal client accepts.

The locked `test_worker_capacity.py` records the start call with a fake client; this checks the
call against the real signature and that only scans get a key (a person's operation keeps
the default). That the server orders tasks by key is not covered here: it needs a Temporal server.
"""

import inspect

from temporalio.client import Client
from temporalio.common import Priority

from fleet.operations.dispatch import WORKFLOW_PRIORITY


def test_the_real_client_start_accepts_a_priority():
    assert "priority" in inspect.signature(Client.start_workflow).parameters


def test_only_scans_have_a_priority_key():
    assert set(WORKFLOW_PRIORITY) == {"HostDiscoveryWorkflow"}
    key = WORKFLOW_PRIORITY["HostDiscoveryWorkflow"].priority_key
    assert key is not None and 3 < key <= 5
    assert Priority.default.priority_key is None
