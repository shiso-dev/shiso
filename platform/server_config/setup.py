"""Setting up a server for one part of an environment: a look (`core.setup.look`), which changes
nothing, and the set-up (`core.setup.apply`), which carries a signed order with the SHA-256 of the
text a person read (docs/protocol/statement-v1.md).

That text and the reason of a refusal come from root through the agent, so SHISO takes neither on
trust, and both can name another client's service or database. They stay in the task's stored
result, which the retention empties, and leave it through one address for who manages servers. No
operation, plan, audit line or message holds a word of them.
"""

import hashlib
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from django.core.exceptions import ValidationError

from base.accounts.authority import AuthorityContext, visible_environments
from base.accounts.models import User
from base.audit import services as audit
from base.audit.redaction import scrub_document
from base.tenancy.models import Environment
from base.tracking import log
from discovery.models import Resource
from fleet.agents.models import Agent, AgentTask
from fleet.operations import approvals, services
from fleet.operations.actions import Action, Targets
from fleet.operations.models import Operation
from fleet.permission_keys import MANAGE_SERVERS
from fleet.service_control import planning
from server_config import checks
from server_config import services as signing
from server_config.models import SignedOrder

LOOK, APPLY = "core.setup.look", "core.setup.apply"
JOB_UNIT = "shiso-job-setup-server.service"
# The limits of the text and of a reason (docs/protocol/agent-v1.md): more is refused, never cut.
MAX_LINES, MAX_LINE, MAX_TEXT = 1024, 8192, 60 * 1024
MAX_VALUE = 8 * 1024  # of one job secret (fleet.agents.job_secrets)
REFUSED = "Refused"  # said of an environment, and of a check or set-up that the server said no to
LOOK_RESULTS = frozenset({"ready", "nothing", "refused"})
APPLY_RESULTS = frozenset({"done", "nothing", "changed", "busy", "refused", "failed"})

MAX_OTHERS = 1024  # a count of what else the code reaches: more is no answer
UNSHOWN = "The server's answer cannot be shown. Check again."
GONE = "What the server said is not kept any more. Check again."
NO_ANSWER = "The server has not answered."
# How a set-up ends that did not do what was asked, in SHISO's words: these are all that is kept.
ENDS = {
    "changed": "The server changed since you read this. Check again.",
    "busy": checks.BUSY,
    "refused": "The server refused.",
    "failed": "The server could not finish the set-up. Set it up again.",
}
UNREADABLE = "The server's answer cannot be read. A person has to look at the server."
FINAL = frozenset(ENDS.values())  # the job said itself what it did: nothing is left unknown

UNKNOWN_ENVIRONMENT = "Unknown environment."
OTHER_SERVER = "This environment's Odoo is on another server."
NO_PART = "This part cannot be set up from SHISO."
CHOOSE_SERVICE = "Choose the Odoo service."
UNKNOWN_SERVICE = "This is no Odoo service of this environment."
NOT_CHECKED = "Check the server first."
NOT_READY = "The last check did not come to a text to approve."
NEWER = "Somebody checked this again. Check again to see the current state."
MOVED = "The environment or its Odoo changed since the check. Check again."


@dataclass(frozen=True)
class Part:
    """One part of an environment that a server can be set up for, declared by its module."""

    fields: frozenset[str]  # what the person who asks gives beside the common arguments
    # (environment, its Odoo service, the arguments) -> (the order's member or None, the databases
    # of this environment it names); raises ValidationError
    build: Callable[
        [Environment, Resource, dict[str, Any]], tuple[dict[str, Any] | None, list[str]]
    ]
    # what the dialog and the environment's page say: a part without a label is not chosen there
    label: str = ""  # "Backups of a database"
    word: str = ""  # "backups", in "Ready: backups, deploys"
    ready_label: str = ""  # "Backups of", before the database
    # the databases to choose from, where the part is for one
    databases: Callable[[Environment, Resource], list[dict[str, Any]]] | None = None
    one_service: bool = False  # only for an environment with exactly one Odoo service
    # what takes one away when its service is gone: typed, with {environment} and {database}
    typed_removal: str = ""


PARTS: dict[str, Part] = {
    "service": Part(frozenset(), lambda environment, runtime, args: (None, []))
}
COMMON = frozenset({"environment", "part", "action", "control", "logs"})


def register_part(name: str, part: Part) -> None:
    """A module calls this in its `ready()`."""
    PARTS[name] = part


def manages_servers(ctx: AuthorityContext) -> bool:
    """The right over every server, held by a person: what the server's own words and the yes
    for it ask for."""
    return ctx.holds(MANAGE_SERVERS, "all") and not ctx.user().is_service_account


def text_sum(lines: list[str]) -> str:
    """The number of a text, as the server makes it: each line with a line break behind it."""
    return hashlib.sha256("".join(f"{line}\n" for line in lines).encode()).hexdigest()


def _is_line(value: Any) -> bool:
    # `isprintable` refuses control characters and those that change the direction of writing
    return isinstance(value, str) and len(value) <= MAX_LINE and value.isprintable()


def read_answer(output: Any, results: frozenset[str]) -> dict[str, Any] | None:
    """The answer of the setup job, or None when it is not one that SHISO can show whole."""
    if not isinstance(output, dict) or not set(output) <= {"result", "text", "reason", "others"}:
        return None
    result, lines, reason = output.get("result"), output.get("text", []), output.get("reason", "")
    if not isinstance(result, str) or result not in results:
        return None
    if not isinstance(lines, list) or len(lines) > MAX_LINES or not all(map(_is_line, lines)):
        return None
    if not _is_line(reason) or sum(len(line.encode()) + 1 for line in lines) > MAX_TEXT:
        return None
    if scrub_document([reason, *lines]) != [reason, *lines]:  # a secret would have to be cut
        return None
    others = output.get("others")
    if "others" in output and not (type(others) is int and 0 <= others <= MAX_OTHERS):
        return None
    return {"result": result, "lines": lines, "reason": reason, "others": others}


def _stored(operation: Operation) -> tuple[bool, Any]:
    """(whether the server answered, what it said; None once the retention has emptied it)."""
    task = AgentTask.objects.filter(operation=operation).first()
    end = task.results.filter(state="succeeded").first() if task else None
    return (False, None) if end is None else (True, end.output)


def shown(operation: Operation) -> dict[str, Any]:
    """What the server said to a look or a set-up, for who manages servers. A set-up shows the text
    of the look it was made from, which is what its approver reads."""
    look = operation
    reason = outcome = ""
    step = services.latest_effects(operation)[0]
    service = (step.get("order") or step["args"]["setup"])["unit"]
    if operation.action_type == APPLY:
        look = Operation.objects.get(pk=step["look"])
        answered, output = _stored(operation)
        end = read_answer(output, APPLY_RESULTS) if answered else None
        if end:
            reason = end["reason"]
            outcome = ENDS.get(end["result"], "")
        elif answered:
            outcome = UNREADABLE
        else:
            outcome = NO_ANSWER
    answered, output = _stored(look)
    found = read_answer(output, LOOK_RESULTS) if answered else None
    if found is None:
        message = NO_ANSWER if not answered else GONE if output is None else UNSHOWN
        nothing: dict[str, Any] = {"result": "", "lines": [], "sum": "", "others": None}
        said = {"reason": reason, "message": message, "outcome": outcome, "service": service}
        return {**nothing, **said}
    return {
        "service": service,
        "result": found["result"],
        "lines": found["lines"],
        "sum": text_sum(found["lines"]),
        "others": found["others"],
        "reason": reason or found["reason"],
        "message": "",
        "outcome": outcome,
    }


# --- the look ----------------------------------------------------------------------------------


def validate_look(arguments: Any) -> dict[str, Any]:
    if not isinstance(arguments, dict) or not COMMON <= set(arguments):
        raise ValidationError({"arguments": [f"Expected {', '.join(sorted(COMMON))}."]})
    part = PARTS.get(str(arguments["part"]))
    fine = (
        part is not None
        and type(arguments["environment"]) is int
        and arguments["action"] in ("allow", "remove")
        and type(arguments["control"]) is bool
        and type(arguments["logs"]) is bool
    )
    if not fine or part is None:
        raise ValidationError({"arguments": [NO_PART if part is None else "Not valid."]})
    # a field with no value is a field not given: a request cannot say more than the part knows
    given = {k: v for k, v in arguments.items() if v is not None}
    if type(given.get("service", 0)) is not int:
        raise ValidationError({"arguments": ["Not valid."]})
    if not set(given) <= COMMON | {"service"} | part.fields:
        raise ValidationError({"arguments": ["An argument that this part does not take."]})
    return given


def services_of(environment_id: int) -> dict[int, Resource]:
    """The adopted Odoo services of an environment, by id."""
    found = planning.serving(environment_id).select_related("host").order_by("name", "pk")
    return {runtime.pk: runtime for runtime in found}


def _chosen(environment: Environment, part: Part, service: int | None) -> checks.Odoo:
    """With several services the person names one: none is taken for them."""
    runtimes = services_of(environment.pk)
    if len(runtimes) > 1 and part.one_service:
        return checks.Odoo(None, checks.SEVERAL)
    if service is None:
        if len(runtimes) > 1:
            return checks.Odoo(None, CHOOSE_SERVICE)
        return checks.odoo_of(environment)
    if service not in runtimes:
        return checks.Odoo(None, UNKNOWN_SERVICE)
    return checks.of_runtime(runtimes[service])


def _odoo(
    environment_id: int, host_id: int, viewer: User, part: Part, arguments: dict[str, Any]
) -> tuple[Environment, Resource]:
    seen = visible_environments(AuthorityContext.for_user(viewer))
    environment = seen.filter(pk=environment_id).first()
    if environment is None:
        raise ValidationError(UNKNOWN_ENVIRONMENT)
    odoo = _chosen(environment, part, arguments.get("service"))
    if odoo.problem:
        raise ValidationError(odoo.problem)
    if odoo.runtime.host_id != host_id:
        raise ValidationError(OTHER_SERVER)
    if (doubt := odoo.runtime.judged()[1]) in planning.DOUBTS:
        raise ValidationError(checks.NOT_SURE[doubt])
    allows = arguments["action"] == "allow"
    if allows and checks.serves_two_clients(odoo.runtime.judged()[0]):
        raise ValidationError(checks.TWO_CLIENTS)
    return environment, odoo.runtime


def _order(look: dict[str, Any], environment: Environment, host_id: int) -> dict[str, Any]:
    """What an order says before a person and a time are known. Asked with a number of no text, so
    that nothing is refused for its form only after somebody has approved it."""
    agent = Agent.objects.get(host_id=host_id, revoked_at__isnull=True)
    order = {
        "kind": "setup",
        "agent_id": str(agent.pk),
        "machine_id": agent.host.machine_id,
        "environment": environment.pk,
        "environment_kind": environment.kind,
        "service": f"systemd:{look['unit']}",
        "authority": "person_with_code",
        "setup": look,
    }
    nobody = str(uuid.UUID(int=0))
    problem = signing.statement_problem(
        {
            **order,
            "version": 1,
            "number": 1,
            "approved_by": "user:1",
            "operation_id": nobody,
            "plan_digest": "0" * 64,
            "expires_at": "2000-01-01T00:00:00Z",
            "setup": {**look, "seen": "0" * 64},
        }
    )
    if problem:
        raise ValidationError(f"SHISO cannot write an order with these values: {problem}.")
    return order


def plan_look(targets: Targets, arguments: dict[str, Any], viewer: User) -> list[dict[str, Any]]:
    host_id = targets[0]["id"]
    part = arguments["part"]
    environment, runtime = _odoo(arguments["environment"], host_id, viewer, PARTS[part], arguments)
    member, databases = PARTS[part].build(environment, runtime, arguments)
    setup = {
        **{k: arguments[k] for k in ("action", "part", "control", "logs")},
        "unit": str(runtime.attributes["unit"]),
        "seen": "",
        **({part: member} if member is not None else {}),
    }
    _order(setup, environment, host_id)
    return [
        {
            "effect": "agent_task",
            "step_id": "step-1",
            "task_type": LOOK,
            "args": {
                "environment": environment.pk,
                "environment_kind": environment.kind,
                "setup": setup,
            },
            "resource": f"host:{host_id}",
            "host_id": host_id,
            "about": {"environment": environment.pk, "part": part, "databases": databases},
        }
    ]


# --- the set-up --------------------------------------------------------------------------------


def validate_apply(arguments: Any) -> dict[str, Any]:
    try:
        if not isinstance(arguments, dict) or set(arguments) != {"look"}:
            raise ValueError
        return {"look": str(uuid.UUID(arguments["look"]))}
    except (ValueError, TypeError, AttributeError):
        raise ValidationError({"arguments": ['Expected {"look": operation id}.']}) from None


def plan_apply(targets: Targets, arguments: dict[str, Any], viewer: User) -> list[dict[str, Any]]:
    """Everything comes from the look: what was asked for is what was shown. SHISO makes the
    number of the text itself, from the bytes that it shows."""
    look = Operation.objects.filter(
        pk=arguments["look"], action_type=LOOK, state=Operation.State.SUCCEEDED, targets=targets
    ).first()
    if look is None:
        raise ValidationError(NOT_CHECKED)
    content = services.latest_revision(look).content
    environment_id = content["arguments"]["environment"]
    newer = Operation.objects.filter(
        action_type=LOOK,
        created_at__gt=look.created_at,
        plan_revisions__content__arguments__environment=environment_id,
    )
    if newer.exists():
        raise ValidationError(NEWER)
    step = content["effects"][0]
    if plan_look(targets, content["arguments"], viewer) != content["effects"]:
        raise ValidationError(MOVED)
    found = shown(look)
    if found["result"] != "ready":
        raise ValidationError(found["message"] or NOT_READY)
    return [
        {
            "effect": "agent_task",
            "step_id": "step-1",
            "task_type": APPLY,
            "args": {"environment": environment_id},
            "resource": step["resource"],
            "host_id": step["host_id"],
            "about": step["about"],
            "look": str(look.pk),
            "order": {**step["args"]["setup"], "seen": found["sum"]},
        }
    ]


def order_values(operation: Operation, task: AgentTask) -> dict[str, str]:
    """The signed order, for the job that the set-up's task starts (`Action.secrets`): signed now,
    from the approved plan, only while planning again still gives that plan and who asked still
    holds the right. {} otherwise."""
    approval = approvals.current_valid_approval(operation)
    if approval is None or not services.holds_capability(
        operation.principal, MANAGE_SERVERS, APPLY, operation.targets
    ):
        return {}
    content = approval.plan_revision.content
    try:
        now = plan_apply(operation.targets, content["arguments"], operation.principal)
    except ValidationError:
        return {}
    if now != content["effects"]:
        return {}
    step = content["effects"][0]
    environment = Environment.objects.get(pk=step["args"]["environment"])
    signed = SignedOrder.objects.filter(task=task).first()  # the caller holds the task's row
    if signed is None:
        fresh = signing.sign(
            {
                **_order(step["order"], environment, step["host_id"]),
                "approved_by": f"user:{approval.approver_id}",
                "operation_id": str(operation.pk),
                "plan_digest": approval.plan_digest,
            }
        )
        signed = SignedOrder.objects.create(task=task, text=fresh.text, signature=fresh.signature)
    cut = range(0, len(signed.text), MAX_VALUE)
    return {
        "signature": signed.signature,
        **{f"statement_{n}": signed.text[start : start + MAX_VALUE] for n, start in enumerate(cut)},
    }


# --- what is kept ------------------------------------------------------------------------------


def _remember(task: AgentTask, answer: dict[str, Any]) -> None:
    from server_config import state  # it reads the parts and the right of this module

    # `issued_at` has whole seconds, and a server's yes of the same second would seem newer
    asked = max(task.issued_at, task.operation.started_at or task.issued_at)
    state.remember(services.latest_effects(task.operation)[0], answer, asked)


def keep_look(task: AgentTask, output: dict[str, Any]) -> dict[str, Any]:
    """The count of others, which has no name in it, outlives the text."""
    answer = read_answer(output, LOOK_RESULTS)
    if answer is not None:
        _remember(task, answer)
    if answer and answer["result"] == "refused":
        return {"result": "refused"}  # no reason and no count: all who see the logs read this
    others = None if answer is None else answer["others"]
    return {"result": "answered", **({} if others is None else {"others": others})}


def said_no(operation: Operation) -> str:
    """`Action.verdict`: from what the operation keeps, which outlives the server's words."""
    kept = (operation.result or {}).get("output") or {}
    return REFUSED if kept.get("result") == "refused" else ""


def keep_apply(task: AgentTask, output: dict[str, Any]) -> dict[str, Any]:
    answer = read_answer(output, APPLY_RESULTS)
    if answer is None:
        return {"reason": UNREADABLE}
    result = answer["result"]
    _remember(task, answer)
    if result == "done":
        _tell(task.operation)
    return {"result": result, **({"reason": ENDS[result]} if result in ENDS else {})}


def _allowed(tick: bool) -> str:
    return "allowed" if tick else "not allowed"


def _ticks_words(order: dict[str, Any]) -> str:
    return f"start and stop {_allowed(order['control'])}, logs {_allowed(order['logs'])}"


def _tell(operation: Operation) -> None:
    """The audit line and the message on the environment, which its people read: this environment's
    databases and nothing of the server's words."""
    step = services.latest_effects(operation)[0]
    about, order = step["about"], step["order"]
    environment = Environment.objects.get(pk=about["environment"])
    approval = operation.approvals.filter(invalidated_at=None).order_by("-approved_at").first()
    approver = approval.approver if approval else None
    ticks = about["part"] == "service"  # nothing of the environment comes or goes with them
    removed = order["action"] == "remove" and not ticks
    audit.record(
        operation.principal,
        f"server_config.environment_{'removed' if removed else 'set_up'}",
        environment,
        client=environment.client,
        detail={
            "part": about["part"],
            "service": order["unit"],
            "databases": ", ".join(about["databases"]),
            "operation": str(operation.pk),
            "approved_by": approver.get_username() if approver else "",
            "control": _allowed(order["control"]),
            "logs": _allowed(order["logs"]),
        },
    )
    if ticks:
        said = f"Changed on the server: {_ticks_words(order)}."
    else:
        did = "Removed from" if removed else "Set up on"
        said = f"{did} the server: {_planned(about)}; {_ticks_words(order)}."
    if len(services_of(environment.pk)) > 1:
        said = f"{said[:-1]} ({order['unit']})."
    log(environment, approver, said)


def _action(title: str, **how: Any) -> Action:
    return Action(
        title=title,
        version=1,
        target_types=frozenset({"host"}),
        capability=MANAGE_SERVERS,
        runs_plan=True,
        refusal="You do not have permission to set up this server.",
        **how,
    )


def _planned(about: dict[str, Any]) -> str:
    """ "Backups of acme_prod"; nothing for the ticks alone, which the row's first words name."""
    return " ".join(filter(None, [PARTS[about["part"]].ready_label, *about["databases"]]))


def _row(what: str, after: str) -> dict[str, Any]:
    return {"what": what, "file": "", "before": "", "after": after}


def _heading(step: dict[str, Any]) -> tuple[str, str]:
    """ "Set up on server erp-01" or "Remove server setup on erp-01"."""
    removes = step["order"]["action"] == "remove" and step["about"]["part"] != "service"
    return ("Remove server setup", " on ") if removes else ("Set up on server", " ")


def _apply_row(step: dict[str, Any]) -> dict[str, Any]:
    order, about = step["order"], step["about"]
    if about["part"] == "service":
        what = "Change what SHISO may do"
    elif order["action"] == "remove":
        what = "Take away from the server"
    else:
        what = "Set up on the server"
    words = [_planned(about), order["unit"], _ticks_words(order)]
    return _row(what, " · ".join(filter(None, words)))


ACTIONS = {
    LOOK: _action(
        "Check server setup",
        validate=validate_look,
        plan=plan_look,
        requires_approval=False,
        keep_result=keep_look,
        verdict=said_no,
        rows=lambda effects, viewer: [
            _row("Look at the server; nothing changes", _planned(e["about"])) for e in effects
        ],
    ),
    APPLY: _action(
        "Set up on server",
        heading_of=_heading,
        validate=validate_apply,
        plan=plan_apply,
        requires_approval=True,
        non_production_exempt=True,
        keep_result=keep_apply,
        verdict=said_no,
        secrets=order_values,
        final_reasons=FINAL,
        rows=lambda effects, viewer: [_apply_row(e) for e in effects],
    ),
}
