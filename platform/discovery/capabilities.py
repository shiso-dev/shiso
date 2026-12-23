"""What the platform can do with a resource (decision 0057, D8 of build-packets-m03).

Computed from the resource on every read, never stored, so it cannot go stale. Each of the eight
capabilities has a state (unsupported | unknown | available | enabled | degraded), the reason for
it, what it needs, its limits and the milestone that delivers it. In M03 only `observe` is ever
`enabled` (when the resource is adopted); everything else the platform will do later is
`available` (could be done once its milestone delivers it) or `unsupported`/`unknown`.
"""

from datetime import datetime
from typing import Any

from discovery.models import Resource
from discovery.observation import freshness, rescan_interval
from fleet.service_control.planning import trouble

K = Resource.Kind
MANAGED_FLAVORS = frozenset({"systemd", "compose"})  # what V1 manages (agent probes and tasks)

# capability -> (milestone, kinds it can ever apply to, what it needs, its limits)
TABLE: dict[str, tuple[str, frozenset[str], list[str], list[str]]] = {
    "observe": (
        "M03",
        frozenset(K.values),
        ["adopted by an operator", "a live agent on the host"],
        ["read only: configuration, state and files the agent may read"],
    ),
    "logs": (
        "M06",
        frozenset({K.RUNTIME}),
        ["adopted", "a systemd unit or Compose service", "agent log task"],
        ["technical logs only, scrubbed"],
    ),
    "restart": (
        "M06",
        frozenset({K.RUNTIME}),
        ["adopted", "a systemd unit or Compose service", "approval", "a lease on the host"],
        ["restarts one environment's own Odoo service; a shared service waits for separation"],
    ),
    "deploy": (
        "M11",
        frozenset({K.RUNTIME}),
        ["adopted", "odoo version and edition known", "a release artifact"],
        ["needs a backup and an approval first"],
    ),
    "backup": (
        "M07",
        frozenset({K.DATABASE, K.FILESTORE}),
        ["adopted", "assigned to an environment", "database access for the agent"],
        ["a database and its filestore are captured together"],
    ),
    "restore": (
        "M08",
        frozenset({K.DATABASE}),
        ["adopted", "a verified backup", "an isolated target"],
        ["never over a live database without approval"],
    ),
    "console": (
        "M06",
        frozenset({K.RUNTIME}),
        ["adopted", "a systemd unit or Compose service", "approval"],
        ["no interactive shell on the host"],
    ),
    "migration": (
        "M13",
        frozenset({K.DATABASE}),
        ["adopted", "a verified backup", "a target version"],
        ["rehearsed before cutover"],
    ),
}


def effective_value(resource: Resource, field: str) -> str:
    """Version or edition: the operator's correction if there is one, else what the scan found."""
    if resource.corrections.get(field):
        return str(resource.corrections[field])
    return str((resource.attributes.get(field) or {}).get("value", "unknown"))


def _observe(resource: Resource, now: datetime) -> tuple[str, str]:
    state = resource.state
    if state == Resource.State.ADOPTED:
        if freshness(resource, now) != "fresh":
            return "degraded", "The observation is out of date or the host is offline."
        minutes = int(rescan_interval().total_seconds() // 60)
        return "enabled", f"adopted; the platform re-scans its host every {minutes} minutes"
    if state == Resource.State.CANDIDATE:
        return "available", "found by a scan; observation starts when an operator accepts it"
    if state == Resource.State.REJECTED:
        return "unsupported", "rejected by an operator"
    return "unsupported", "no longer found on the host"


def _other(name: str, resource: Resource, in_a_list: bool) -> tuple[str, str]:
    kinds = TABLE[name][1]
    if resource.kind not in kinds:
        return "unsupported", f"does not apply to a {resource.kind.replace('_', ' ')}"
    if resource.state != Resource.State.ADOPTED:
        return "unknown", "not adopted: accept the resource first"
    if resource.kind == K.RUNTIME and resource.flavor not in MANAGED_FLAVORS:
        return (
            "unsupported",
            f"V1 manages systemd units and Compose services, not {resource.flavor}",
        )
    if name in ("deploy", "console") and "unknown" in (
        effective_value(resource, "version"),
        effective_value(resource, "edition"),
    ):
        return "unsupported", "odoo version or edition is unknown: set it when adopting"
    if name in ("backup", "restore", "migration") and resource.kind == K.DATABASE:
        if resource.environment_id is None:
            return "unsupported", "not assigned to an environment"
    if name == "restart":
        # shortcut: a list says "enabled" without asking, because `trouble` costs queries for each
        # row; the page and the refusal say it. Ask for the whole page at once if a list shows it.
        controllable, why = (True, "") if in_a_list else trouble(resource)
        if why:  # unknown whose service it is: an administrator still can, through the server
            return "unknown" if controllable else "unsupported", why
        return "enabled", "the server's helper.toml must allow it; production waits for approval"
    return "available", f"not enabled yet: delivered by {TABLE[name][0]}"


# isolation (decision 0113) -> (milestone that delivers the fix, why restart and deploy wait)
SEPARATION = {
    "needs_separation": ("M13", "needs a separation plan"),
    "same_project_not_approved": ("M06", "needs an approved sharing arrangement"),
}


def capabilities(
    resource: Resource, now: datetime, *, in_a_list: bool = False
) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for name, (milestone, _, prerequisites, limitations) in TABLE.items():
        state, reason = (
            _observe(resource, now) if name == "observe" else _other(name, resource, in_a_list)
        )
        adopted = resource.state == Resource.State.ADOPTED  # before that, accepting comes first
        if (
            name in ("restart", "deploy")
            and adopted
            and resource.derived.get("isolation") in SEPARATION
        ):
            milestone, reason = SEPARATION[resource.derived["isolation"]]
            state = "unsupported"
        out[name] = {
            "state": state, "reason": reason, "prerequisites": prerequisites,
            "limitations": limitations, "milestone": milestone,
        }  # fmt: skip
    return out
