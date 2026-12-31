"""What SHISO knows of an environment's server setup: kept from the setup job's answers, said on
the environment's page, and what its dialog can ask for. Words only, no name of anything else on
the server: everybody who sees the environment reads them."""

from datetime import datetime
from typing import Any

from django.utils import timezone

from base.accounts.action_reasons import NotAllowed
from base.accounts.authority import AuthorityContext
from base.tenancy.models import Environment
from discovery.models import Resource
from fleet.agents.models import Agent
from fleet.permission_keys import DISCOVER_HOSTS
from fleet.service_control import planning
from server_config import checks, setup
from server_config.models import EnvironmentSetup

NOT_SET_UP = "Not set up"
REFUSED = setup.REFUSED
_ALLOW = "Open the server and choose Allow operations…"
_CHOOSE = "Choose Server setup… in the gear menu."
NO_PERMISSION = "{} allows no operations from SHISO yet. " + _ALLOW
OLD_KEY = "{} has an old key of SHISO. " + _ALLOW
WAITING = "Waiting for approval"
NOTHING_TO_SET_UP = NotAllowed("This environment has no Odoo to set up.")
# the operations of a server are seen with that right only, so a check could be asked and never read
NOT_SEEN = (
    "Setting up a server also needs the permission “Run scans”: without it you cannot see what the "
    "server answers."
)
OTHER_KEY, OTHER_HOST = "the server has an old key of SHISO", "it was set up on another server"
NO_KEY_THERE = "the server allows no operations from SHISO"
ALLOWED_AGAIN = "the server was allowed again since the last check"
OTHER_UNIT = "it was set up for another Odoo service"
OTHER_KIND = "it was set up for another kind of environment"


def kept_under(order: dict[str, Any]) -> tuple[str, int]:
    """What a set-up record is for: the part, and the database's number where it has one."""
    part = order["part"]
    return part, (order.get(part) or {}).get("database_number", 0)


def remember(step: dict[str, Any], answer: dict[str, Any], asked: datetime | None = None) -> None:
    """`step` is the look's or the set-up's planned step, `answer` what `read_answer` gave, `asked`
    when the server was asked: an answer that arrives late is no newer than its question."""
    order = step.get("order") or step["args"]["setup"]
    result, removes = answer["result"], order["action"] == "remove"
    # "nothing": the server is as asked already, to a look and to an order alike
    did = result in ("done", "nothing")
    environment_id = step["args"]["environment"]
    rows = EnvironmentSetup.objects.filter(environment=environment_id)
    # the two ticks belong to one service: the others keep theirs
    of_service = rows.filter(host_id=step["host_id"], unit=order.get("unit", ""))
    part, number = kept_under(order)
    if did and removes and part != "service":
        rows.filter(part=part, database_number=number).delete()
        of_service.update(control=order["control"], read_logs=order["logs"])  # of what stays
        return
    ticks = {"control": order["control"], "read_logs": order["logs"]}
    if part == "service":
        if did:
            of_service.update(**ticks)
        return
    fields: dict[str, Any] = {}
    if did:
        fields = {"set_up": True, "refused": False, **ticks}
    elif result in ("refused", "ready"):
        fields = {"refused": result == "refused"}
    if answer.get("others") is not None:
        fields["others"] = answer["others"]
    # a text to approve is no row of its own: it only ends an earlier refusal
    if not fields or (fields == {"refused": False} and not rows.filter(part=part).exists()):
        return
    EnvironmentSetup.objects.update_or_create(
        environment_id=environment_id,
        part=part,
        database_number=number,
        defaults=fields,
        create_defaults={
            "host_id": step["host_id"],
            "unit": order.get("unit", ""),
            "environment_kind": step["args"].get("environment_kind", ""),
            "database": next(iter(step["about"]["databases"]), ""),
            **fields,
        },
    )
    if did:  # where and for what it stands now, and the ticks that the service has
        rows.filter(part=part, database_number=number).update(
            host_id=step["host_id"],
            unit=order["unit"],
            environment_kind=Environment.objects.get(pk=environment_id).kind,
            seen_at=asked or timezone.now(),
        )
        of_service.update(**ticks)


def _agent(host_id: int) -> Agent | None:
    return Agent.objects.filter(host_id=host_id, revoked_at__isnull=True).first()


def _keys(host_id: int) -> list[str]:
    agent = _agent(host_id)
    return (agent and agent.server_keys) or []


def _key_is_current(host_id: int) -> bool:
    return Agent.approval_key() in _keys(host_id)


def _yes_since(row: EnvironmentSetup) -> str | None:
    """What the server's yes says against a set-up. Taking the yes back removes every job, so only
    what was seen since it was given stands."""
    agent = _agent(row.host_id)
    if not agent or not agent.server_keys:
        return NO_KEY_THERE
    if Agent.approval_key() not in agent.server_keys:
        return OTHER_KEY
    since = agent.server_keys_since
    return ALLOWED_AGAIN if since and row.seen_at < since else None


def _outdated(
    environment: Environment, rows: list[EnvironmentSetup], runtimes: list[Resource]
) -> list[str]:
    hosts = {r.host_id for r in runtimes}
    current = {(r.host_id, str(r.attributes.get("unit"))) for r in runtimes}
    found = []
    for row in rows:
        if against := _yes_since(row):
            found.append(against)
        if runtimes and row.host_id not in hosts:
            found.append(OTHER_HOST)
        elif runtimes and (row.host_id, row.unit) not in current:
            found.append(OTHER_UNIT)
        if row.environment_kind != environment.kind:
            found.append(OTHER_KIND)
    return list(dict.fromkeys(found))


def _ready(rows: list[EnvironmentSetup], several: bool) -> str:
    """ "backups, start and stop". The two ticks belong to a service, so of several each says its
    own, and a service added later is not taken as ready too."""
    units: dict[str, list[EnvironmentSetup]] = {}
    for row in rows:
        units.setdefault(row.unit, []).append(row)
    said: dict[str, list[str]] = {}  # the words -> the services they are true of
    for unit, of_unit in units.items():
        parts = [setup.PARTS[r.part].word for r in of_unit if r.part in setup.PARTS]
        ticks = [(of_unit[0].control, "start and stop"), (of_unit[0].read_logs, "logs")]
        words = ", ".join(dict.fromkeys([*parts, *(word for tick, word in ticks if tick)]))
        said.setdefault(words, []).append(unit)
    if not several:
        return ", ".join(said)
    return "; ".join(f"{words} for {', '.join(of)}" for words, of in said.items())


def _next_step(ctx: AuthorityContext, environment: Environment) -> str:
    """What the person can do about an outdated set-up, "" for who is not offered "Server setup…":
    the gear's item, or first the way to allow operations where the item asks for it."""
    reason = check(ctx, environment, ready=True)
    if reason is None:
        return _CHOOSE
    return _ALLOW if reason.endswith(_ALLOW) else ""


def words(
    environment: Environment,
    rows: list[EnvironmentSetup],
    ctx: AuthorityContext,
    *,
    waiting: bool,
) -> str:
    ready = [row for row in rows if row.set_up]
    runtimes = list(setup.services_of(environment.pk).values()) if ready else []
    if outdated := _outdated(environment, ready, runtimes):
        said = f"Outdated: {', '.join(outdated)}"
    elif ready:
        said = f"Ready: {_ready(ready, len(runtimes) > 1)}"
    elif waiting:
        said = WAITING
    else:
        said = REFUSED if any(row.refused for row in rows) else NOT_SET_UP
    if said == NOT_SET_UP and not setup.services_of(environment.pk):
        said = str(NOTHING_TO_SET_UP)
    if waiting and said != WAITING:
        said = f"{said} · {WAITING}"
    sentences = [said]
    if outdated and not waiting and (step := _next_step(ctx, environment)):
        sentences.append(step)
    if others := max((row.others or 0 for row in rows), default=0):
        things = "thing" if others == 1 else "things"
        sentences.append(f"This Odoo's code can also reach {others} {things} of others")
    if len(sentences) == 1:
        return said
    return " ".join(s if s.endswith((".", "…")) else f"{s}." for s in sentences)


def _blocked(odoo: checks.Odoo, *, set_up: bool) -> str | None:
    """Why nothing can be asked of this service. One that two clients use allows nothing new, and
    what is set up for it can still be taken away."""
    if odoo.problem:
        return odoo.problem
    host = odoo.runtime.host
    if not _key_is_current(host.pk):
        return (OLD_KEY if _keys(host.pk) else NO_PERMISSION).format(host.name)
    if (doubt := odoo.runtime.judged()[1]) in planning.DOUBTS:
        return checks.NOT_SURE[doubt]
    if not set_up and checks.serves_two_clients(odoo.runtime.judged()[0]):
        return checks.TWO_CLIENTS
    return None


def check(ctx: AuthorityContext, environment: Environment, *, ready: bool) -> str | None:
    """Whether the button is offered: `ready` asks for the gear's item, which takes over from the
    header's button once a part is set up. With several services, one that can be is enough."""
    if not setup.manages_servers(ctx):
        return NotAllowed(setup.ACTIONS[setup.LOOK].refusal)
    rows = EnvironmentSetup.objects.filter(environment=environment, set_up=True)
    if rows.exists() != ready:
        return NotAllowed("Offered in another place.")
    if not ctx.holds(DISCOVER_HOSTS, "all"):
        return NOT_SEEN
    runtimes = setup.services_of(environment.pk).values()
    if len(runtimes) > 1:
        reasons = [_blocked(checks.of_runtime(runtime), set_up=ready) for runtime in runtimes]
        return reasons[0] if all(reasons) else None
    odoo = checks.odoo_of(environment)
    if odoo.problem in (checks.NO_SERVER, checks.NO_SERVICE):
        return NOTHING_TO_SET_UP
    return _blocked(odoo, set_up=ready)


def _service(
    environment: Environment,
    runtime: Resource,
    rows: list[EnvironmentSetup],
    several: bool,
) -> dict[str, Any]:
    """What the dialog can ask of one service."""
    reason = _blocked(checks.of_runtime(runtime), set_up=bool(rows))
    two = not reason and checks.serves_two_clients(runtime.judged()[0])
    # `job remove server` took the ticks: only a set-up seen since then says what they are
    first = next((row for row in rows if _yes_since(row) != ALLOWED_AGAIN), None)
    parts = []
    for key, part in setup.PARTS.items():
        if not part.label:
            continue
        alone = checks.SEVERAL if several and part.one_service else ""
        if two:
            alone = checks.TWO_CLIENTS
        databases = (
            part.databases(environment, runtime) if part.databases and not (reason or alone) else []
        )
        named = {"label": part.label, "ready_label": part.ready_label}
        parts.append({"key": key, **named, "reason": alone, "databases": databases})
    return {
        "id": runtime.pk,
        "host": runtime.host_id,
        "server": runtime.host.name,
        "unit": str(runtime.attributes.get("unit") or runtime.name),
        "reason": reason or "",
        # a right is given by a tick and never offered ticked; every order carries both
        "control": first.control if first else False,
        "logs": first.read_logs if first else False,
        "parts": parts,
        "ready": [
            {
                "part": row.part,
                "database": row.database_number,
                "name": row.database,
                "label": " ".join(filter(None, [setup.PARTS[row.part].ready_label, row.database])),
            }
            for row in rows
            if row.part in setup.PARTS
        ],
    }


def _gone(environment: Environment, rows: list[EnvironmentSetup]) -> list[dict[str, str]]:
    """What stands for a service that is no more: no order reaches it, only typing on the server."""
    found = []
    for row in rows:
        part = setup.PARTS.get(row.part)
        if part and part.typed_removal:
            command = part.typed_removal.format(
                environment=environment.pk, database=row.database_number
            )
            label = f"{part.ready_label} {row.database}"
            found.append({"label": label, "server": row.host.name, "command": command})
    return found


def choices(environment: Environment) -> dict[str, Any]:
    """What the dialog can ask for, for who manages servers."""
    runtimes = list(setup.services_of(environment.pk).values())
    rows = list(
        EnvironmentSetup.objects.filter(environment=environment, set_up=True)
        .select_related("host")
        .order_by("part", "database")
    )
    of = {(r.host_id, str(r.attributes.get("unit"))): r for r in runtimes}
    return {
        "services": [
            _service(
                environment,
                runtime,
                [row for row in rows if of.get((row.host_id, row.unit)) == runtime],
                len(runtimes) > 1,
            )
            for runtime in runtimes
        ],
        "gone": _gone(environment, [row for row in rows if (row.host_id, row.unit) not in of]),
        # the window then offers what is ready once more
        "outdated": bool(_outdated(environment, rows, runtimes)),
    }
