"""Registry of action types: version, validate(arguments) and plan(targets, arguments) each.

`noop.echo` runs inside the worker; `agent.noop_marker` (A5) runs one `noop.marker` task on a
host through its agent; `host.discover` (M03) scans a host with four read-only tasks. The host an
action works on is its one `host` target (decision 0041), never an argument.
"""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.db import models

from base.accounts import permission_keys
from base.accounts.authority import AuthorityContext
from base.accounts.models import User
from base.tenancy.models import Environment
from fleet.service_control import planning as service_control

Targets = list[dict[str, Any]]


@dataclass(frozen=True)
class Action:
    title: str
    version: int
    validate: Callable[[Any], dict[str, Any]]
    # The steps, for the person who asks (a refusal names only what they may see).
    plan: Callable[[Targets, dict[str, Any], User], list[dict[str, Any]]]
    requires_approval: bool  # True: waits for an explicit approval (fleet.operations.approvals)
    # Which target types the action accepts; a host action takes exactly one host.
    target_types: frozenset[str] = frozenset({"client", "project", "environment"})
    workflow: str = "OperationWorkflow"  # the Temporal workflow type that runs it
    client_title: str = ""
    # The capability a person needs over every target (None: only the target scope applies).
    capability: str | None = None
    # In place of it where the targets are production; None: the same one.
    production_capability: str | None = None
    # The level "Can request" is enough, as for a step that only looks. Never for an action that
    # waits for an approval, which would then be asked for by who may only request it.
    request_is_enough: bool = False
    # Its workflow holds a place of the main worker while it waits for a server: `hold_place`.
    holds_place: bool = False
    # M06-7: True means "requires_approval, except when no target is production" (decision 0170).
    # Decided per operation from its targets by `needs_approval`, never by the caller.
    non_production_exempt: bool = False
    # A person who holds the capability at any level may ask for it; it then waits for another.
    can_be_requested: bool = False
    # True: the worker hands the planned steps to the agent, one after the other, if planning again
    # still gives the same ones. A step may start a job that runs for hours (`watch`, see
    # fleet.agents.steps.watch_of).
    runs_plan: bool = False
    # Which steps an operation has where its plan does not list them (None: the plan's agent
    # steps). An agent only gets a task made from one of these (`fleet.agents.steps.ensure_task`).
    steps: Callable[[Any], list[dict[str, Any]]] | None = None  # (Operation)
    # What must hold besides the plan's steps before SHISO says an operation succeeded, where its
    # work goes beyond them (None: nothing).
    complete: Callable[[Any], bool] | None = None  # (Operation)
    # The agent task that asks such a job to stop, with {"unit", "invocation_id"}. Without one the
    # operation cannot be cancelled while it runs.
    cancel_task: str = ""
    # Why nobody can ever cancel one, where it needs no approval and has no `cancel_task`.
    uncancellable: str = "This operation cannot be cancelled."
    # Looks at each answer about such a job before anything of it is stored: gives back what may be
    # stored, with "state", "invocation_id" and "cursor", or raises ValidationError. It sees the
    # answer only and always decides the same, because an agent may send one twice. None: all of it
    # is stored.
    check_answer: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    # Reasons of `keep_result` with which a step that changes something has failed for certain,
    # because the job said itself what it did: nobody has to look, and nothing stays held.
    final_reasons: frozenset[str] = frozenset()
    # What a person without the capability reads.
    refusal: str = "Your role does not allow this operation on these targets."
    # What the job of this operation's task needs to know, by name ({} for a step that needs
    # nothing): only the operation's own values. No request can name one (fleet.agents.job_secrets).
    secrets: Callable[[Any, Any], dict[str, str]] | None = None  # (Operation, AgentTask)
    # How much of the server's memory each job of this operation may use, in MB: asked when its
    # start is made, so it is no part of the plan. Jobs with such a limit run one after another on
    # a server, and an operation whose turn it is not waits. None: its jobs do neither.
    job_memory: Callable[[Any], int] | None = None  # (Operation)
    # What the start of a watched job says beside its planned arguments, asked as `job_memory` is:
    # a change of it while the operation waits fails no plan.
    start_args: Callable[[Any], dict[str, Any]] | None = None  # (Operation)
    # What the operation keeps of a step's answer, which all who see its logs read (None: all of
    # it). A "reason" in what it keeps means the step failed, for that reason (not for a job that is
    # watched: its own end decides).
    keep_result: Callable[[Any, dict[str, Any]], dict[str, Any]] | None = (
        None  # (AgentTask, output)
    )
    # A word that a person reads in place of "Succeeded" or "Failed", with its look in the
    # operation's `status_look`; "" for none. The stored status stays.
    verdict: Callable[[Any], str] | None = None  # (Operation)

    # What each of these operations is about, beside its targets, as far as this person may see it:
    # {operation id: name}. For the title; asked once for a whole list.
    subjects: Callable[[list[Any], AuthorityContext], dict[Any, str]] | None = None
    # For a title that depends on the plan: its first step -> (the title, the words before the
    # targets' names).
    heading_of: Callable[[dict[str, Any]], tuple[str, str]] | None = None
    # The tab Plan: (effects, the person who reads) -> rows of "what", "file", "before", "after".
    # None: the general shape (`fleet.operations.plan_rows`).
    rows: Callable[[list[dict[str, Any]], User], list[dict[str, Any]]] | None = None

    def __post_init__(self) -> None:
        if self.request_is_enough and self.requires_approval:
            raise ImproperlyConfigured(
                f"The operation {self.title!r} needs an approval, so the level to request is not "
                "enough to run it."
            )

    # Portal base (decision 0134): the wording a portal user will see; no SHISO user reaches it.
    def heading(
        self,
        names: list[str],
        *,
        client: bool = False,
        subject: str = "",
        step: dict[str, Any] | None = None,
    ) -> str:
        title = self.client_title if client and self.client_title else self.title
        on = " on "
        if step and self.heading_of:
            title, on = self.heading_of(step)
        title = f"{title} {subject}" if subject else title
        return f"{title}{on}{', '.join(names)}" if names else title


def involves_production_targets(targets: Targets) -> bool:
    """True when a target is a production environment, or a project or client that holds one."""
    ids: dict[str, list[int]] = {"environment": [], "project": [], "client": []}
    for target in targets:
        ids.get(target["type"], []).append(target["id"])
    return Environment.objects.filter(
        models.Q(pk__in=ids["environment"])
        | models.Q(project_id__in=ids["project"])
        | models.Q(client_id__in=ids["client"]),
        kind=Environment.Kind.PRODUCTION,
    ).exists()


def reach(effects: Sequence[dict[str, Any]]) -> tuple[list[int], bool]:
    """Whom a plan reaches: the other environments its effects are `shared` with, and whether
    something is `unassigned` (nobody can tell whose it is). Every check of a right, of the
    approval and of the code asks this."""
    shared = sorted({pk for effect in effects for pk in effect.get("shared", ())})
    return shared, any(effect.get("unassigned") for effect in effects)


def reads_check(effects: Sequence[dict[str, Any]]) -> bool:
    """The plan was made from a stored look at the server: its effects say whom it reaches."""
    return any("shared" in effect or "unassigned" in effect for effect in effects)


def production_class(
    action_type: str, targets: Targets, effects: Sequence[dict[str, Any]] = ()
) -> bool:
    """Production for the approval code and the capability level: a plan that reaches beyond its
    targets, a production target, or, for an action that can be exempt, a server target (the
    service on it may serve production) or a service whose isolation is not `own` (decision 0171
    point 14), or any mix that holds one of them (decision 0170, fail closed)."""
    on_host = ACTIONS[action_type].non_production_exempt and any(
        t["type"] == "host" for t in targets
    )
    shared = ACTIONS[action_type].non_production_exempt and service_control.not_own(targets)
    return any(reach(effects)) or on_host or shared or involves_production_targets(targets)


def needs_approval(
    action_type: str, targets: Targets, effects: Sequence[dict[str, Any]] = ()
) -> bool:
    """Whether an operation waits for approval: the action's own rule, except that an action that
    can be exempt is exempt when the operation is not production class."""
    action = ACTIONS[action_type]
    if not action.requires_approval:
        return False
    return not action.non_production_exempt or production_class(action_type, targets, effects)


def waits_for_approval(operation: Any, effects: Sequence[dict[str, Any]] = ()) -> bool:
    """A request always waits; any other operation by `needs_approval`."""
    return bool(operation.is_request) or needs_approval(
        operation.action_type, operation.targets, effects
    )


def _validate_echo(arguments: Any) -> dict[str, Any]:
    message = arguments.get("message") if isinstance(arguments, dict) else None
    if (
        not isinstance(arguments, dict)
        or set(arguments) != {"message"}
        or not isinstance(message, str)
        or not 1 <= len(message) <= 500
    ):
        raise ValidationError({"arguments": ['Expected {"message": 1-500 characters}.']})
    return {"message": message}


MARKER_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}", re.ASCII)
MAX_SLEEP_MS = 120_000


def _validate_agent_marker(arguments: Any) -> dict[str, Any]:
    """{"name": marker file name, "sleep_ms": 0..120000 (optional)}. The host is the operation's
    target; its existence and its agent are checked when the step runs."""
    ok = isinstance(arguments, dict) and set(arguments) <= {"name", "sleep_ms"}
    ok = ok and isinstance(arguments.get("name"), str)
    ok = ok and bool(MARKER_NAME.fullmatch(arguments["name"]))
    ok = ok and (
        "sleep_ms" not in arguments
        or (type(arguments["sleep_ms"]) is int and 0 <= arguments["sleep_ms"] <= MAX_SLEEP_MS)
    )
    if not ok:
        raise ValidationError(
            {"arguments": ['Expected {"name": [a-z0-9_-]{1,32}, "sleep_ms"?: 0-120000}.']}
        )
    return dict(arguments)


def _validate_no_arguments(arguments: Any) -> dict[str, Any]:
    if arguments != {}:
        raise ValidationError({"arguments": ["Expected {}."]})
    return {}


def _row(what: str, after: str = "") -> dict[str, Any]:
    return {"what": what, "file": "", "before": "", "after": after}


def agent_step(targets: Targets, arguments: dict[str, Any]) -> dict[str, Any]:
    """The task an `agent.noop_marker` operation runs on its host: what `run_agent_task` is given.
    The resource is the host, so the lease and the fencing generation are the host's."""
    host_id: int = targets[0]["id"]
    args: dict[str, Any] = {"name": arguments["name"]}
    if "sleep_ms" in arguments:
        args["sleep_ms"] = arguments["sleep_ms"]
    return {
        "step_id": "step-1",
        "task_type": "noop.marker",
        "args": args,
        "resource": f"host:{host_id}",
        "host_id": host_id,
    }


def _service_action(verb: str) -> Action:
    return Action(
        title=f"{verb.capitalize()} service",
        version=1,
        validate=service_control.validate,
        plan=lambda targets, arguments, viewer: service_control.plan(
            verb, targets, arguments, viewer
        ),
        requires_approval=True,
        non_production_exempt=True,
        can_be_requested=True,
        capability=permission_keys.RESTART_SERVICE,
        target_types=frozenset({"environment", "host"}),
        runs_plan=True,
        refusal="You do not have permission to control services on these targets.",
        rows=lambda effects, viewer: service_control.rows(verb, effects),
    )


SERVICE_ACTIONS = {f"core.service.{verb}": verb for verb in ("restart", "start", "stop")}

ACTIONS: dict[str, Action] = {
    **{key: _service_action(verb) for key, verb in SERVICE_ACTIONS.items()},
    # Read-only, so no approval (decision 0041); the four probes are issued by its own workflow.
    "host.discover": Action(
        title="Host scan",
        version=1,
        validate=_validate_no_arguments,
        plan=lambda targets, arguments, viewer: [{"effect": "discover", "host": targets[0]["id"]}],
        requires_approval=False,
        target_types=frozenset({"host"}),
        workflow="HostDiscoveryWorkflow",
        uncancellable="A scan cannot be cancelled.",
        rows=lambda effects, viewer: [_row("Scan the server", after="Nothing on it changes")],
    ),
}


def _module(action: Action) -> str:
    return action.plan.__module__.partition(".")[0]


def register(key: str, action: Action) -> None:
    """Add an action of another module; it calls this in its `ready()`, which Django runs again
    when the list of apps is set again."""
    if key in ACTIONS and _module(ACTIONS[key]) != _module(action):
        raise ImproperlyConfigured(
            f"Two modules register the operation {key}: {_module(ACTIONS[key])} and "
            f"{_module(action)}."
        )
    ACTIONS[key] = action


# Test-only actions: registered only when the settings set `SHISO_TEST_ACTIONS`.
if getattr(settings, "SHISO_TEST_ACTIONS", False):
    ACTIONS.update(
        {
            "noop.echo": Action(
                title="Echo test",
                client_title="Test request",
                version=1,
                validate=_validate_echo,
                plan=lambda targets, arguments, viewer: [
                    {"effect": "echo", "message": arguments["message"]}
                ],
                requires_approval=True,
                rows=lambda effects, viewer: [
                    _row("Send back a message", e.get("message", "")) for e in effects
                ],
            ),
            "agent.noop_marker": Action(
                title="Agent test",
                version=1,
                validate=_validate_agent_marker,
                plan=lambda targets, arguments, viewer: [
                    {"effect": "agent_task", **agent_step(targets, arguments)}
                ],
                requires_approval=True,
                target_types=frozenset({"host"}),
                rows=lambda effects, viewer: [
                    _row("Write a marker file", e.get("args", {}).get("name", "")) for e in effects
                ],
            ),
        }
    )


# The words for the tasks an operation runs. A task that is an action itself has its title.
STEP_TITLES = {
    "core.backup.start": "Start backup",
    "core.fetch.start": "Fetch code",
    "core.fetch.status": "Follow code fetch",
    "core.place.start": "Put code in place",
    "core.place.status": "Follow code placement",
    "core.backup.status": "Check backup",
    "core.backup.cancel": "Cancel backup",
    "core.deploy.check": "Check the server",
    "core.setup.look": "Check server setup",
    "core.setup.apply": "Set up on server",
    "core.deploy.facts": "Read Odoo version and modules",
    "core.transfer.status": "Check the server's transfer",
    "core.transfer.test": "Test from the server",
    "core.transfer.send": "Send the backup to storage",
    "core.transfer.cancel": "Ask the sending to stop",
    "discover.systemd": "Scan systemd services",
    "discover.compose": "Scan Docker Compose",
    "discover.odoo_files": "Scan Odoo files",
    "discover.edge": "Scan the web server",
    "host.facts": "Read server facts",
    "noop.marker": "Write a marker file",
}


# For a person, what SHISO knows about a step that needs attention (`AgentTask.attention_reason`).
ATTENTION_WORDS = {
    "no_result": "SHISO gave the step to the server and heard no outcome in time. "
    "It does not know whether the step ran.",
    "interrupted": "The step was interrupted on the server. "
    "SHISO does not know whether it finished.",
    "stale_fence": "This step's lease was no longer the current one, "
    "so SHISO does not count the server's answer.",
    "still_stopping": "The step ended without success while the service was still stopping. "
    "It may stop a little later.",
    "job_may_run": "The server did not confirm that the job started, but it may be running.",
    "start_not_readable": "SHISO could not read the server's answer about starting the job, "
    "so it cannot follow it. The job may be running.",
    "agent_protocol_unsupported": "The server's agent runs a version that SHISO does not "
    "accept for changes, so its answer does not count. The change may have been made.",
}


def step_title(task_type: str) -> str:
    action = ACTIONS.get(task_type)
    return action.title if action else STEP_TITLES.get(task_type, task_type)


def action_choices() -> list[tuple[str, str]]:
    """The `action_type` choices, read from the registry when asked (Odoo's dynamic selection)."""
    return [(key, action.title) for key, action in ACTIONS.items()]
