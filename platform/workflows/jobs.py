"""The operations, scans and sweeps this module brings to the main worker
(`base/runner/worker.py`)."""

from workflows import activities, discovery_activities
from workflows.discovery import HostDiscoveryWorkflow
from workflows.operation import OperationWorkflow
from workflows.rescan import RescanWorkflow
from workflows.sweep import LeaseSweepWorkflow

WORKFLOWS = [OperationWorkflow, HostDiscoveryWorkflow, LeaseSweepWorkflow, RescanWorkflow]
ACTIVITIES = [*activities.ALL, *discovery_activities.ALL]
