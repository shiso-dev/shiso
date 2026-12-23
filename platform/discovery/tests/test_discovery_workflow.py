"""C3, a scan through the whole platform chain: operation -> outbox -> dispatcher -> Temporal
HostDiscoveryWorkflow -> `run_agent_task` -> database -> ingestion. Real dispatcher and worker
processes; the agent is a thread that answers the four tasks the way the real agent does
(accepted, started, succeeded, through `record_result`), with outputs the real agent recorded
against the stub fixtures. The real agent on a real host is `scripts/acceptance/c3_scan.sh`.

`SHISO_RECORD_HISTORIES=1 pytest platform/discovery/tests/test_discovery_workflow.py` records the
replay
fixture `workflows/histories/host_discover.json`.
"""

import pytest

from base.configuration.models import Setting
from base.configuration.values import forget
from base.tests.a5_harness import make_worker as make_worker
from base.tests.discovery_workflow_helpers import outputs
from base.tests.outbox_helpers import admin_and_client as admin_and_client
from base.tests.outbox_helpers import committed
from base.tests.outbox_helpers import workflow_ids as workflow_ids
from base.tests.workflow_helpers import activities_run, outcome, record_history
from discovery.models import Resource, Scan
from fleet.agents.models import AgentTask
from fleet.tests.agents_helpers import make_agent as enrolled_agent
from fleet.tests.discovery_workflow_helpers import answering, start_scan

pytestmark = pytest.mark.integration


@committed
def test_a_scan_runs_without_approval_ingests_and_a_second_scan_creates_no_resource(
    admin_and_client, workflow_ids, make_worker
):
    admin, _ = admin_and_client
    agent, _ = enrolled_agent()
    make_worker()
    with answering(agent, outputs()):
        operation, workflow_id = start_scan(admin, agent, workflow_ids)
        assert outcome(workflow_id) == "succeeded"
        first_count = Resource.objects.count()
        second, second_id = start_scan(admin, agent, workflow_ids)
        assert outcome(second_id) == "succeeded"

    scan = Scan.objects.get(operation=operation)
    operation.refresh_from_db()
    assert (scan.state, scan.host_id) == ("succeeded", agent.host_id)
    assert scan.probes["odoo_files.configs"]["status"] == "ok"  # mirrored here; the next test not
    assert operation.state == "succeeded"
    assert operation.result and operation.result["scan_id"] == scan.pk
    assert first_count > 0 and Resource.objects.count() == first_count  # same identities
    assert Scan.objects.get(operation=second).state == "succeeded"
    assert not Resource.objects.exclude(state="candidate").exists()  # a scan adopts nothing
    assert activities_run(workflow_id) == [
        "begin_scan", "run_agent_task", "run_agent_task", "run_agent_task", "run_agent_task",
        "close_scan", "finish",
    ]  # fmt: skip
    record_history(workflow_id, "host_discover")


@committed
def test_probes_that_report_denied_make_a_partial_scan_that_still_succeeds(
    admin_and_client, workflow_ids, make_worker
):
    admin, _ = admin_and_client
    agent, _ = enrolled_agent()
    make_worker()
    with answering(agent, outputs("odoo_files")):  # the stub host without its mirrored configs
        operation, workflow_id = start_scan(admin, agent, workflow_ids)
        assert outcome(workflow_id) == "succeeded"
    scan = Scan.objects.get(operation=operation)
    assert (scan.state, scan.partial) == ("succeeded", True)
    assert scan.probes["odoo_files.configs"]["status"] == "denied"
    assert scan.probes["odoo_files.addons"]["status"] == "ok"
    assert Resource.objects.exists()  # what was readable is still inventory


@committed
def test_an_agent_that_never_asks_for_the_task_fails_the_scan_with_the_ttl_reason(
    admin_and_client, workflow_ids, make_worker
):
    admin, _ = admin_and_client
    agent, _ = enrolled_agent()  # enrolled and "live", but nothing polls: it is offline
    # a task lives 2 s: far below what the screen accepts
    Setting.objects.filter(key="fleet.task_ttl_seconds").update(floor=1, value="2")
    forget()  # a bare update fires no save signal; the cached value would still be the old one
    make_worker()
    operation, workflow_id = start_scan(admin, agent, workflow_ids)
    assert outcome(workflow_id) == "failed"
    scan = Scan.objects.get(operation=operation)
    operation.refresh_from_db()
    assert scan.state == "failed" and "expired" in scan.reason
    assert scan.reason.startswith("discover.systemd:")
    assert operation.state == "failed" and not Resource.objects.exists()
    assert AgentTask.objects.filter(operation=operation).count() == 1  # it stopped at the first
