"""Restart, start and stop as actions of an environment and of an Odoo service: which of them a
record offers to whom, when one is grey and why, and what its window shows. Asking writes nothing;
the operation is then made at the operations address, where the same rules refuse."""

from collections.abc import Sequence
from typing import Any

from django.core.exceptions import ValidationError
from django.db.models import Q
from rest_framework.request import Request

from base.accounts import permission_keys
from base.accounts.action_reasons import NotAllowed
from base.accounts.authority import AuthorityContext
from base.accounts.models import User
from base.tenancy.models import Environment
from base.view_engine.model_api import ModelAction
from fleet.agents.models import Host
from fleet.agents.services import host_status
from fleet.operations import approvals, record_filters, services
from fleet.operations.actions import ACTIONS, Targets, needs_approval
from fleet.operations.models import Operation
from fleet.permission_keys import DISCOVER_HOSTS
from fleet.service_control import planning

VERBS = {"restart": "restarted", "start": "started", "stop": "stopped"}  # with what each does
NOT_OFFERED = "Offered in another place."
OFFLINE = "The server is offline."
S = Operation.State
UNDER_WAY: dict[str, str] = {
    S.REQUESTED: "waiting to start",
    S.PLANNING: "waiting to start",
    S.WAITING_FOR_APPROVAL: "waiting for approval",
    S.QUEUED: "waiting to start",
    S.RUNNING: "running",
    S.CANCELING: "running",
    S.VERIFYING: "running",
}


def action_type(verb: str) -> str:
    return f"core.service.{verb}"


def _fits(verb: str, runtimes: Sequence[Any]) -> bool:
    """All running: restart and stop. All stopped: start. Mixed or unknown: all three."""
    states = {runtime.runs() for runtime in runtimes}
    if states == {True}:
        return verb != "start"
    return verb == "start" if states == {False} else True


def _under_way(on: Q) -> str:
    """Why nothing else is offered: the oldest of these operations that waits or runs."""
    found = (
        Operation.objects.filter(
            on, action_type__in=[action_type(v) for v in VERBS], state__in=UNDER_WAY
        )
        .order_by("created_at")
        .values_list("action_type", "state")
        .first()
    )
    return f"A {found[0].rpartition('.')[2]} is {UNDER_WAY[found[1]]}." if found else ""


def _blocked(
    verb: str,
    targets: Targets,
    arguments: dict[str, str],
    person: User,
    runtimes: Sequence[Any],
    on: Q,
) -> str | None:
    """Why the button is grey for who may use it, or None."""
    if why := _under_way(on | record_filters.on_services(runtimes)):
        return why
    try:
        ACTIONS[action_type(verb)].plan(targets, arguments, person)
    except ValidationError as exc:
        return str(exc.messages[0])
    hosts = Host.objects.filter(pk__in=[r.host_id for r in runtimes]).prefetch_related("agents")
    return OFFLINE if any(host_status(host) != Host.State.ENROLLED for host in hosts) else None


def _environment_targets(environment: Environment) -> Targets:
    return [{"type": "environment", "id": environment.pk}]


def check_environment(
    ctx: AuthorityContext, environment: Environment, verb: str, ask: bool
) -> str | None:
    """`ask`: the button that asks for it, offered to who may not do it themselves."""
    runtimes = list(planning.serving(environment.pk))
    if not runtimes or not _fits(verb, runtimes):
        return NotAllowed(NOT_OFFERED)
    person, targets, kind = ctx.user(), _environment_targets(environment), action_type(verb)
    does = services.holds_capability(person, permission_keys.RESTART_SERVICE, kind, targets)
    offered = not does and services.may_request(person, kind, targets) if ask else does
    if not offered:
        return NotAllowed(ACTIONS[kind].refusal)
    on = Q(target_rows__target_environment=environment)
    return _blocked(verb, targets, {}, person, runtimes, on)


def _named(runtime: Any) -> dict[str, str]:
    """The arguments that name this service on its server."""
    if runtime.flavor == "systemd":
        return {"unit": runtime.attributes.get("unit") or ""}
    return {"container": runtime.status.get("container") or ""}


def check_service(ctx: AuthorityContext, resource: Any, verb: str) -> str | None:
    """On the page of one Odoo service: for who may control it on its server."""
    if resource.kind != "runtime" or resource.state != "adopted" or not _fits(verb, [resource]):
        return NotAllowed(NOT_OFFERED)
    person, kind = ctx.user(), action_type(verb)
    targets = [{"type": "host", "id": resource.host_id}]
    if not (
        ctx.holds(DISCOVER_HOSTS, "all")
        and services.holds_capability(person, permission_keys.RESTART_SERVICE, kind, targets)
    ):
        return NotAllowed(ACTIONS[kind].refusal)
    return _blocked(verb, targets, _named(resource), person, [resource], record_filters.NONE)


def _consequence(verb: str, services_count: int, *, waits: bool, code: bool) -> str:
    what = "The service is" if services_count == 1 else "The services are"
    if code:
        when = "after you approve it with your two-step code"
    else:
        when = "once somebody else has approved it" if waits else "now"
    return f"{what} {VERBS[verb]} {when}."


def _serves_production(runtime: Any) -> bool:
    """Also when nobody can tell whom the service serves."""
    environments = runtime.certain_environments()
    production = Environment.objects.filter(pk__in=environments, kind=Environment.Kind.PRODUCTION)
    return None in environments or production.exists()


def answer(
    request: Request,
    verb: str,
    targets: Targets,
    arguments: dict[str, str],
    *,
    ask: bool,
    production: bool,
) -> dict[str, Any]:
    """What the window needs before the operation is made."""
    person: User = request.user  # type: ignore[assignment]
    kind = action_type(verb)
    effects = services.plan_content(kind, targets, arguments, person)["effects"]
    waits = ask or needs_approval(kind, targets, effects)
    code = not ask and approvals.approves_at_once(person, kind, targets, effects)
    servers = {}
    if AuthorityContext.for_user(person).holds(DISCOVER_HOSTS, "all"):
        hosts = Host.objects.filter(pk__in=[e["host_id"] for e in effects])
        servers = dict(hosts.values_list("pk", "name"))
    answered_by = ""
    if waits and not code:
        excluded = (person.pk,)
        answered_by = approvals.waits_words(ask, kind, targets, effects, excluded, person)
    return {
        "request": ask,
        "services": [
            {
                "name": e["args"].get("unit") or e["args"].get("container"),
                **({"server": servers[e["host_id"]]} if servers else {}),
            }
            for e in effects
        ],
        "production": production,
        "code": code,
        "answered_by": answered_by,
        "consequence": _consequence(verb, len(effects), waits=waits, code=code),
    }


def environment_button(verb: str, ask: bool) -> ModelAction:
    def check(ctx: AuthorityContext, environment: Any) -> str | None:
        return check_environment(ctx, environment, verb, ask)

    def run(request: Request, environment: Any, data: dict[str, Any]) -> dict[str, Any]:
        targets = _environment_targets(environment)
        production = environment.kind == Environment.Kind.PRODUCTION
        return answer(request, verb, targets, {}, ask=ask, production=production)

    key = f"request_{verb}" if ask else verb
    return ModelAction(key=key, check=check, run=run, operation="read", shows_reason=True)


def service_button(verb: str) -> ModelAction:
    def check(ctx: AuthorityContext, resource: Any) -> str | None:
        return check_service(ctx, resource, verb)

    def run(request: Request, resource: Any, data: dict[str, Any]) -> dict[str, Any]:
        targets = [{"type": "host", "id": resource.host_id}]
        production = _serves_production(resource)
        return answer(request, verb, targets, _named(resource), ask=False, production=production)

    return ModelAction(key=verb, check=check, run=run, operation="read", shows_reason=True)
