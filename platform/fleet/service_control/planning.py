"""Arguments, targets and plan of `core.service.restart|start|stop` (decisions 0155, 0170, 0116).

An operation controls one service. Its target is one environment (the platform finds the adopted
Odoo service that serves it) or one server plus `{"unit": "<name>.service"}`. A service that serves
more than one environment is refused, naming every one, before anything is planned or issued. This
module is imported by `fleet.operations.actions`, so it must not import `fleet.operations`.
"""

import re
from typing import Any

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db.models import F

from base.tenancy.models import Environment

# The agent's own pattern for a unit, narrowed so that `<host id>.<unit>` fits the 127 characters a
# lease resource name may have (`service:<host id>.<unit>`).
UNIT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,90}\.service", re.ASCII)
# derived["isolation"] values that mean more than one environment is affected (decision 0116).
SHARED_ISOLATIONS = ("needs_separation", "same_project_not_approved")
Targets = list[dict[str, Any]]


def validate(arguments: Any) -> dict[str, Any]:
    """{} (the service is found from the environment) or {"unit": <exact name>} (on a server)."""
    ok = isinstance(arguments, dict) and set(arguments) <= {"unit"}
    ok = ok and ("unit" not in arguments or _is_unit(arguments["unit"]))
    if not ok:
        raise ValidationError({"arguments": ['Expected {} or {"unit": "<exact name>.service"}.']})
    return dict(arguments)


def _is_unit(value: Any) -> bool:
    return isinstance(value, str) and ".." not in value and bool(UNIT.fullmatch(value))


def _refuse(field: str, message: str) -> ValidationError:
    return ValidationError({field: [message]})


def _serving(environment_id: int) -> Any:
    """The adopted runtimes whose last scan found them serving a database of the environment."""
    resources = apps.get_model("discovery", "Resource")
    return resources.objects.filter(
        kind="runtime",
        state="adopted",
        relations_out__kind="serves",
        relations_out__last_scan=F("last_scan"),
        relations_out__target__environment_id=environment_id,
    ).distinct()


def not_own(targets: Targets) -> bool:
    """True when a service an environment target controls is not `own` (decision 0171 point 14):
    unknown, an empty `derived`, or shared. Such a service may also serve production, so the
    operation counts as production class (fail closed)."""
    return any(
        r.derived.get("isolation") != "own"
        for t in targets
        if t["type"] == "environment"
        for r in _serving(t["id"])
    )


def _runtime(targets: Targets, arguments: dict[str, Any]) -> Any:
    """The one adopted systemd Odoo service the operation controls."""
    resources = apps.get_model("discovery", "Resource")
    adopted = resources.objects.filter(kind="runtime", state="adopted")
    if len(targets) != 1:
        raise _refuse("targets", "Control one service at a time: give exactly one target.")
    target = targets[0]
    if target["type"] == "host":
        if "unit" not in arguments:
            raise _refuse("arguments", 'A server target needs {"unit": "<name>.service"}.')
        found = list(adopted.filter(host_id=target["id"], attributes__unit=arguments["unit"]))
        none = "That unit is not an adopted Odoo service on this server."
    else:
        if "unit" in arguments:
            raise _refuse("arguments", "An environment target finds its service itself.")
        found = list(_serving(target["id"]))
        none = "This environment has no adopted Odoo service."
    if len(found) != 1:
        raise _refuse("targets", none if not found else "This environment has several services.")
    if found[0].flavor != "systemd":
        raise _refuse(
            "targets",
            "Only systemd services can be controlled yet; containers wait for container IDs.",
        )
    return found[0]


def _affected(runtime: Any) -> str:
    ids = [m["environment"] for m in runtime.derived.get("members", [])]
    envs = Environment.objects.filter(pk__in=ids).select_related("client", "project").order_by("pk")
    return ", ".join(f"{e.name} ({e.project.name}, {e.client.name})" for e in envs)


def plan(verb: str, targets: Targets, arguments: dict[str, Any]) -> list[dict[str, Any]]:
    runtime = _runtime(targets, arguments)
    if runtime.derived.get("isolation") in SHARED_ISOLATIONS:
        raise _refuse(
            "targets",
            f"{runtime.attributes['unit']} is shared by more than one environment; "
            f"it cannot be {verb}ed alone. Affected: {_affected(runtime)}.",
        )
    unit = runtime.attributes["unit"]
    return [
        {
            "effect": "agent_task",
            "step_id": "step-1",
            "task_type": f"core.service.{verb}",
            "args": {"unit": unit},
            "resource": f"service:{runtime.host_id}.{unit}",
            "host_id": runtime.host_id,
        }
    ]
