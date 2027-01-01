"""Restart, start and stop as actions of an environment and of an Odoo service: which of them a
record offers to whom, when one is grey and why, and what its window shows. Asking writes nothing;
the operation is then made at the operations address, where the same rules refuse."""

from collections.abc import Sequence
from typing import Any

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db.models import Q
from rest_framework.request import Request

from base.accounts import permission_keys
from base.accounts.action_reasons import NotAllowed
from base.accounts.authority import AuthorityContext, visible_clients, visible_environments
from base.accounts.models import User
from base.tenancy.models import Environment
from base.view_engine import access
from base.view_engine.model_api import ModelAction
from fleet.agents.models import AgentTask, Host
from fleet.agents.services import host_status
from fleet.operations import approvals, record_filters, services
from fleet.operations.actions import ACTIONS, Targets, needs_approval, reach
from fleet.operations.models import Operation
from fleet.permission_keys import DISCOVER_HOSTS
from fleet.service_control import planning

VERBS = ("restart", "start", "stop")
NOT_OFFERED = "Offered in another place."
OFFLINE = "The server is offline."
S = Operation.State
UNDER_WAY: dict[str, str] = {
    S.REQUESTED: "queued",
    S.PLANNING: "queued",
    S.WAITING_FOR_APPROVAL: "waiting for approval",
    S.QUEUED: "queued",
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
    return services.under_way_words(found[0], UNDER_WAY[found[1]]) if found else ""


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


NOBODY_WORKS = "Nobody can work in this Odoo"
EFFECT = {  # what the people in that Odoo notice
    "restart": f"{NOBODY_WORKS} until it answers again.",
    "start": "People can work in this Odoo again once it answers.",
    "stop": f"{NOBODY_WORKS}, and its scheduled actions do not run, until somebody starts it. "
    "PostgreSQL keeps running. It may start again when the server restarts.",
}
ON_APPROVAL = " This happens once somebody else has approved it."
UNKNOWN_USERS = "SHISO does not know which environments use it."
OTHERS_USE = "Other environments also use it."


def _serves_production(runtime: Any) -> bool:
    """Also when nobody can tell whom the service serves."""
    environments = runtime.certain_environments()
    production = Environment.objects.filter(pk__in=environments, kind=Environment.Kind.PRODUCTION)
    return None in environments or production.exists()


def whose(targets: Targets, effects: list[dict[str, Any]], viewer: User) -> dict[str, Any]:
    """The client and environments a window names, each only for who may see it, and a sentence for
    what else the service serves: never whose, never how many."""
    ctx = AuthorityContext.for_user(viewer)
    own = {t["id"] for t in targets if t["type"] == "environment"}
    shared, unknown = reach(effects)
    served: set[int | None] = set(shared)
    if not own:
        for runtime in _runtimes_of(effects):
            served |= runtime.certain_environments()
    ids = own or {pk for pk in served if pk is not None}
    names, _ = planning.affected_each(ids, viewer)
    client = (
        visible_clients(ctx).filter(environments__pk__in=own).values_list("name", flat=True).first()
    )
    hidden = len(ids) - len(names) if not own else len(set(shared) - own)
    if unknown or None in served:
        also = UNKNOWN_USERS
    else:
        also = OTHERS_USE if hidden else ""
    return {
        "client": client or "",
        "environments": [{"name": name, "production": prod} for name, prod in names],
        "also": also,
    }


def _runtimes_of(effects: list[dict[str, Any]]) -> list[Any]:
    """The adopted Odoo service of each effect of a service plan, in their order."""
    resources = apps.get_model("discovery", "Resource")
    adopted = resources.objects.filter(kind="runtime", state="adopted")
    on_hosts = list(adopted.filter(host_id__in=[e["host_id"] for e in effects]))
    return [
        runtime
        for effect in effects
        for runtime in on_hosts
        if runtime.host_id == effect["host_id"]
        and _named(runtime).items() <= effect["args"].items()
    ]


def service_name(effect: dict[str, Any]) -> str:
    return str(effect["args"].get("unit") or effect["args"].get("container"))


def _named_value(runtime: Any) -> str:
    return next(iter(_named(runtime).values()))


def _services(
    verb: str, effects: list[dict[str, Any]], servers: dict[int, str]
) -> list[dict[str, str]]:
    """Each service of the window; of several, also what happens to it."""
    runs = {(r.host_id, _named_value(r)): r.runs() for r in _runtimes_of(effects)}
    found = []
    for effect in effects:
        row = {"name": service_name(effect)}
        if server := servers.get(effect["host_id"]):
            row["server"] = server
        running = runs.get((effect["host_id"], row["name"]))
        if len(effects) > 1 and running is not None:
            started = "" if verb == "stop" else ", will be started"
            row["state"] = "running" if running else f"stopped{started}"
        found.append(row)
    return found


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
        "services": _services(verb, effects, servers),
        **whose(targets, effects, person),
        "production": production,
        "code": code,
        "answered_by": answered_by,
        "consequence": EFFECT[verb] + (ON_APPROVAL if waits and not code else ""),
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


def _service_verb(operation: Operation) -> str:
    """ "restart" of a restart, start or stop; "" of any other operation."""
    verb = operation.action_type.rpartition(".")[2]
    return verb if operation.action_type == action_type(verb) and verb in VERBS else ""


def window_of(operation: Operation, viewer: User) -> dict[str, Any] | None:
    """What the window Approve says about a restart, start or stop."""
    if not (verb := _service_verb(operation)):
        return None
    effects = services.latest_effects(operation)
    return {
        "consequence": EFFECT[verb],
        "services": [service_name(effect) for effect in effects],
        **whose(operation.targets, effects, viewer),
    }


def _listed_services(effects: list[dict[str, Any]]) -> str:
    return " and ".join(service_name(effect) for effect in effects)


def failure_note(operation: Operation, viewer: User) -> dict[str, Any] | None:
    """What a failed restart, start or stop did and did not do, and what to do next. `{time}` in
    the text is `at`, in the reader's own clock."""
    verb = _service_verb(operation)
    if not verb or operation.state != Operation.State.FAILED:
        return None
    effects = services.latest_effects(operation)
    tasks = AgentTask.objects.filter(operation=operation)
    ended = dict(tasks.values_list("step_id", "state"))
    # a step the agent never asked for did not happen; one it took and left open may have
    offered = set(tasks.exclude(last_offered_at=None).values_list("step_id", flat=True))
    bad: set[str] = {AgentTask.State.FAILED, AgentTask.State.REJECTED}
    failed = [e for e in effects if ended.get(e["step_id"]) in bad]
    untouched, open_ = [], []
    for effect in effects:
        state = ended.get(effect["step_id"])
        if state is None or (state == AgentTask.State.PENDING and effect["step_id"] not in offered):
            untouched.append(effect)
        elif state not in {*bad, AgentTask.State.SUCCEEDED}:
            open_.append(effect)
    ctx = AuthorityContext.for_user(viewer)
    seen = access.load().scoped("discovery.Resource", ctx)
    runtimes = _runtimes_of(failed)
    shown = [r for r in runtimes if seen.filter(pk=r.pk).exists()]
    links = [{"label": _named_value(r), "href": f"/resources/{r.pk}"} for r in shown]
    own = [t["id"] for t in operation.targets if t["type"] == "environment"]
    environments = list(visible_environments(ctx).filter(pk__in=own))
    links += [{"label": e.name, "href": f"/environments/{e.pk}"} for e in environments]
    parts, at = [], None
    if failed:
        part = f"{_listed_services(failed)} did not {verb}"
        if len(runtimes) == 1 and shown and (running := shown[0].runs()) is not None:
            part += f"; last seen {'running' if running else 'stopped'}, {{time}}"
            at = shown[0].last_seen.isoformat()
        parts.append(f"{part}.")
    if untouched:
        were = "was" if len(untouched) == 1 else "were"
        parts.append(f"{_listed_services(untouched)} {were} not touched.")
    if open_:
        names = _listed_services(open_)
        parts.append(f"SHISO does not know what happened to {names}.")
    log = f"Read the log of {_listed_services(failed)}, then " if failed else ""
    where = "the page of the service"
    if own:
        where = environments[0].name if environments else "the environment"
    parts.append(f"{log}{verb} again from {where}.")
    return {"text": " ".join(parts), "at": at, "links": links}
