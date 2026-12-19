"""The `host.discover` action (M03): scan a host with four read-only agent tasks.

Added to fleet's registry in `DiscoveryConfig.ready`. Read-only, so no approval (decision 0041);
the four probes are issued by its own workflow.
"""

from discovery.scans import TASK_TYPES
from fleet.agents import tasks
from fleet.operations.actions import ACTIONS, Action, validate_no_arguments


def register() -> None:
    ACTIONS["host.discover"] = Action(
        title="Host scan",
        version=1,
        validate=validate_no_arguments,
        plan=lambda targets, arguments: [{"effect": "discover", "host": targets[0]["id"]}],
        requires_approval=False,
        target_types=frozenset({"host"}),
        workflow="HostDiscoveryWorkflow",
    )
    tasks.OBSERVATION_TYPES.update(TASK_TYPES)
