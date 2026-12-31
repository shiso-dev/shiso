"""Arguments, targets and plan of `core.service.restart|start|stop` (decisions 0155, 0170, 0116).

The target is one environment (the platform finds every adopted Odoo service that serves it, one
step each) or one server plus `{"unit": "<name>.service"}` or `{"container": "<name>"}`. A
container is named, never given by ID: the helper on the server looks up its current one. If one of
the services serves more than one environment, the whole operation is refused, naming who is
affected, before anything is planned or issued. If nobody can tell which environments one of them
serves, only an administrator controls it, through its server. This module is imported by
`fleet.operations.actions`, so it must not import `fleet.operations`.
"""

import re
from collections.abc import Sequence
from typing import Any

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db.models import F

from base.accounts.authority import AuthorityContext, visible_environments
from base.accounts.models import User
from base.tenancy.models import Environment

# The agent's own patterns, narrowed so that `<host id>.<name>` fits the 127 characters a lease
# resource name may have (`service:<host id>.<name>`). The helper and the logs, which take no lease,
# allow a container name of 128: a name of 100 to 128 characters can be read, not controlled.
NAMES = {
    "unit": re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,90}\.service", re.ASCII),
    "container": re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{1,98}", re.ASCII),
}
# derived["isolation"] values that mean more than one environment is affected (decision 0116).
SHARED_ISOLATIONS = ("needs_separation", "same_project_not_approved")
# How long a started Odoo may take to answer: the agent's own limit.
ANSWER_SECONDS = 120
UNCERTAIN = (
    "SHISO cannot tell for certain which environments this Odoo service serves, so it cannot be "
    "controlled from an environment. An administrator can control it from its server, by the name "
    "of the service."
)
MOVED = (
    "This Odoo service was found with another configuration file or in another folder than before, "
    "so it may be another service with the same name. An administrator has to accept this change "
    "of the server first. Until then only an administrator can control it, from its server, by "
    "the name of the service."
)
REPLACED = (
    "SHISO cannot tell whose Odoo service this is: its database was assigned before this service "
    "was found, was moved to another environment by somebody who is not an administrator, or was "
    "used by another service that is no longer on its server. An administrator has to assign the "
    "database to its environment again first. Until then only an administrator can control it, "
    "from its server, by the name of the service."
)
DOUBTS = {"moved": MOVED, "replaced": REPLACED}
NOT_FOUND = (
    "The last scan of the server did not find this service: its container was removed, or another "
    "service has the name of its container now. It can be controlled again once a scan finds it. "
    "An administrator can scan the server."
)
Targets = list[dict[str, Any]]


def validate(arguments: Any) -> dict[str, Any]:
    """{} (the services are found from the environment), or one unit or container (on a server)."""
    ok = isinstance(arguments, dict) and set(arguments) <= set(NAMES) and len(arguments) <= 1
    if not ok or not all(_is_name(kind, name) for kind, name in arguments.items()):
        raise _refuse(
            "arguments",
            'Expected {}, {"unit": "<exact name>.service"} or {"container": "<exact name>"}.',
        )
    return dict(arguments)


def _is_name(kind: str, value: Any) -> bool:
    return isinstance(value, str) and ".." not in value and bool(NAMES[kind].fullmatch(value))


def _refuse(field: str, message: str) -> ValidationError:
    return ValidationError({field: [message]})


def serving_of(environment_ids: Sequence[int]) -> Any:
    """The adopted runtimes whose last scan found them serving a database of one of these
    environments: a row for each pair, which `served` names."""
    resources = apps.get_model("discovery", "Resource")
    found = resources.objects.filter(
        kind="runtime",
        state="adopted",
        relations_out__kind="serves",
        relations_out__last_scan=F("last_scan"),
        relations_out__target__environment_id__in=environment_ids,
    )
    return found.annotate(served=F("relations_out__target__environment_id")).distinct()


def serving(environment_id: int) -> Any:
    """The adopted runtimes that serve the environment."""
    return serving_of([environment_id])


def not_own(targets: Targets) -> bool:
    """True when a service an environment target controls is not `own` (decision 0171 point 14):
    unknown, an empty `derived`, or shared. Such a service may also serve production, so the
    operation counts as production class (fail closed). One whose environments are not certain is
    never controlled from an environment at all: `plan` refuses it."""
    return any(
        r.derived.get("isolation") != "own"
        for t in targets
        if t["type"] == "environment"
        for r in serving(t["id"])
    )


def _runtimes(targets: Targets, arguments: dict[str, Any]) -> list[Any]:
    """The adopted Odoo services the operation controls, by name and then by server."""
    resources = apps.get_model("discovery", "Resource")
    adopted = resources.objects.filter(kind="runtime", state="adopted")
    if len(targets) != 1:
        raise _refuse("targets", "Give exactly one environment or server.")
    target = targets[0]
    found: Any
    if target["type"] == "host":
        if not arguments:
            raise _refuse("arguments", "A server target needs a unit or a container.")
        on_server = adopted.filter(host_id=target["id"])
        if "unit" in arguments:
            found = on_server.filter(flavor="systemd", attributes__unit=arguments["unit"])
        else:
            named = on_server.filter(flavor="compose", status__container=arguments["container"])
            found = [r for r in named if not _missing(r)] or named  # who has the name now
        none = "That is not an adopted Odoo service on this server."
    else:
        if arguments:
            raise _refuse("arguments", "An environment target finds its services itself.")
        found = serving(target["id"])
        none = "This environment has no adopted Odoo service."
    runtimes = sorted(found, key=lambda r: (r.name, r.host_id))
    if not runtimes:
        raise _refuse("targets", none)
    return runtimes


def _missing(runtime: Any) -> bool:
    """A later scan that could ask Docker did not find this Compose service, or found the name of
    its container on another. (A stopped systemd unit may not be listed: this is not for units.)"""
    later = {"host_id": runtime.host_id, "state": "succeeded", "pk__gt": runtime.last_scan_id}
    asked = apps.get_model("discovery", "Scan").objects.filter(
        probes__contains={"compose.docker": {"status": "ok"}}, **later
    )
    renamed = apps.get_model("discovery", "Resource").objects.filter(
        kind="runtime",
        host_id=runtime.host_id,
        status__container=runtime.status.get("container"),
        last_scan__gt=runtime.last_scan_id,
    )
    return bool(asked.exists() or renamed.exists())


def _service(runtime: Any) -> tuple[str, str]:
    """("unit" or "container", its name). A service that has no such name is refused."""
    if runtime.flavor == "systemd":
        unit = runtime.attributes.get("unit")
        if not _is_name("unit", unit):  # a template or an instance, or too long for a lease
            raise _refuse("targets", "A systemd unit with this name cannot be controlled.")
        return "unit", unit
    if runtime.flavor != "compose":
        raise _refuse("targets", "Only systemd units and Compose services can be controlled.")
    if not (runtime.attributes.get("project") and runtime.attributes.get("service")):
        raise _refuse(
            "targets", "A container outside Compose cannot be told from the others on its server."
        )
    if _missing(runtime):
        raise _refuse("targets", NOT_FOUND)
    count = runtime.status.get("containers")
    if count != 1:
        raise _refuse(
            "targets",
            f"This service has {count or 'an unknown number of'} containers; SHISO can control a "
            "service with one.",
        )
    name = runtime.status.get("container")
    if not _is_name("container", name):  # too long for a lease, or cut by the scan: never shortened
        raise _refuse("targets", "The name of this service's container is too long or not valid.")
    return "container", name


def trouble(runtime: Any) -> tuple[bool, str]:
    """For the service's page: (whether an administrator can still control it, why not everybody
    with the permission can), or (True, "")."""
    try:
        _service(runtime)
    except ValidationError as exc:
        return False, exc.messages[0]
    return True, _uncertain(runtime)


def _uncertain(runtime: Any) -> str:
    """Why the service cannot be controlled from an environment, or "". It names no service and no
    client: they may be another client's."""
    environments, doubt = runtime.judged()
    return DOUBTS.get(doubt, UNCERTAIN) if doubt or None in environments else ""


def _members(runtime: Any, viewer: User) -> str:
    return affected({m["environment"] for m in runtime.derived.get("members", [])}, viewer)


def under_project(environment: Environment) -> str:
    """The project first, unless the environment's name says so already."""
    start = f"{environment.project.name} / "
    return environment.name if environment.name.startswith(start) else f"{start}{environment.name}"


def affected_each(ids: set[int], viewer: User) -> tuple[list[tuple[str, bool]], str]:
    """These environments: the ones the person may see by name, each with whether it is
    production, the others as a count, so nothing of another client reaches them (0095)."""
    visible = visible_environments(AuthorityContext.for_user(viewer)).filter(pk__in=ids)
    envs = visible.select_related("client", "project").order_by("pk")
    names = [
        (f"{under_project(e)} ({e.client.name})", e.kind == Environment.Kind.PRODUCTION)
        for e in envs
    ]
    hidden = len(ids) - len(names)
    noun = "environment" if hidden == 1 else "environments"
    return names, f"{hidden} other {noun} that you cannot see" if hidden else ""


def affected(ids: set[int], viewer: User) -> str:
    """The same in one sentence part."""
    names, others = affected_each(ids, viewer)
    named = ", ".join(name for name, _ in names)
    return " and ".join(part for part in (named, others) if part)


def rows(verb: str, effects: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The plan of `plan` as the tab Plan lists it."""
    names = [e.get("args", {}) for e in effects]
    return [
        {
            "what": f"{verb.capitalize()} the service {a.get('unit') or a.get('container', '')}",
            "file": "",
            "before": "",
            "after": "",
        }
        for a in names
    ]


def probe_id(environment_id: int) -> str:
    """The id of an environment's probe in its server's own `probe-targets` file."""
    return f"e{environment_id}"


def _arguments(
    verb: str, service: tuple[str, str], environments: set[int | None]
) -> dict[str, Any]:
    args: dict[str, Any] = dict([service])
    one = next(iter(environments)) if len(environments) == 1 else None
    if verb == "stop" or one is None:
        return args  # an uncertain one: the probe may ask another service whether it answers
    return {**args, "probe": probe_id(one), "wait_seconds": ANSWER_SECONDS}


def plan(
    verb: str, targets: Targets, arguments: dict[str, Any], viewer: User
) -> list[dict[str, Any]]:
    """One step per service, in the order they run: a stop goes backwards. `viewer` is the person
    who reads a refusal."""
    runtimes = _runtimes(targets, arguments)
    certain = {r.pk: r.certain_environments() for r in runtimes}
    # From an environment, for everybody: a wrong link would stop another environment's Odoo. It
    # comes first and names no service, because the service may be another client's.
    if targets[0]["type"] == "environment":
        for runtime in runtimes:
            if None in certain[runtime.pk]:
                raise _refuse("targets", _uncertain(runtime))
    members = [(runtime, _service(runtime)) for runtime in runtimes]
    for runtime, (_, name) in members:
        if (
            runtime.derived.get("isolation") in SHARED_ISOLATIONS
            or len(certain[runtime.pk] - {None}) > 1
        ):
            raise _refuse(
                "targets",
                f"{name} is shared by more than one environment; it cannot "
                f"be controlled alone. Affected: {_members(runtime, viewer)}.",
            )
    if verb == "stop":
        members.reverse()
    return [
        {
            "effect": "agent_task",
            "step_id": f"step-{number}",
            "task_type": f"core.service.{verb}",
            "args": _arguments(verb, service, certain[runtime.pk]),
            "resource": f"service:{runtime.host_id}.{service[1]}",
            "host_id": runtime.host_id,
        }
        for number, (runtime, service) in enumerate(members, start=1)
    ]
