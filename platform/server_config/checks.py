"""A server's answer about a deploy to one environment's Odoo (`core.deploy.check`): the step that
asks, the strict reading of the answer, what an operation keeps of it, and whether a deploy can be
asked. The server's own words can name another client's service or database: only administrators
read those."""

import re
from collections.abc import Sequence
from typing import Any, NamedTuple

from django.core.exceptions import ValidationError
from django.utils import timezone

from base.accounts.authority import AuthorityContext
from base.accounts.models import User
from base.tenancy.models import Environment
from discovery.models import Resource
from fleet.agents import steps
from fleet.agents.models import Agent, AgentTask
from fleet.service_control import planning

TASK = "core.deploy.check"
# What the server's lists and texts may hold (docs/protocol/schemas/task-result.json).
MAX_LIST, MAX_TEXT = 1024, 8192
TEXTS = ("environment", "environment_kind", "service", "release")
LISTS = ("changed", "shared", "shared_text", "addons_path", "addons_path_ignored")
FREE = re.compile(r"\d{1,15}")  # MB free for a copy of the database; left out when unknown
MARK = re.compile(r"[0-9a-f]{64}")
RELEASE = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]{0,199})?", re.ASCII)  # as the signed order
DATABASE = re.compile(r"[A-Za-z0-9_.-]{1,63}")

GENERAL = "The server refused. An administrator can read why under the environment's readiness."
UNREADABLE = "The server's answer cannot be read. Check again."
BUSY = "Another job works on this environment now. Check again when it has ended."
TWO_CLIENTS = "This Odoo service serves more than one client, so nothing can be set up for it."
NO_SERVER = "SHISO knows no server of this environment."
NO_SERVICE = "This environment has no adopted Odoo service."
NO_AGENT = "The server of this environment has no agent."
SEVERAL = "This environment has more than one Odoo service. Exactly one is needed."
DOCKER = "This Odoo runs in Docker, which SHISO does not deploy to yet."
BAD_NAME = "The Odoo service of this environment has a name that SHISO does not use in a deploy."
ON_SERVER = "It is on the server {}."  # for those who may see servers
# for each of `planning.DOUBTS`: what ends the doubt
NOT_SURE = {
    "moved": "This Odoo service was found with another configuration file or folder than before, "
    "so it may be another service. An administrator has to accept this change of the server first.",
    "replaced": "SHISO cannot tell that this Odoo service still belongs to this environment. An "
    "administrator has to assign its database to the environment again.",
}
ONE_ENVIRONMENT = "A check asks about one environment."
UNPLACED = "It shares with something that SHISO cannot place in an environment."
NEVER = "Nobody has checked this server yet."
UNDER_WAY = "A check of this server is under way."
DID_NOT_END = "The last check did not finish on the server. Check again."
DID_NOT_RUN = "The server's agent did not run the last check. Check again."
TOO_OLD = "The agent on the server is too old for this check. Update it, then check again."
LONG_AGO = "The server has not been looked at for a while. Check again."
NOT_SET_UP = "The server is not set up for deploys to this environment."
NOT_REPAIRED = (
    "An unfinished deploy could not be put back and stands half done on the server. A person has "
    "to look at the server: the journal of its deploy job says what stands in the way."
)
BAD_STATE = (
    "A file of SHISO's set-up on the server is missing or was changed. A person has to look at "
    "the server."
)
DISK_FULL = "The disk of the server is full. Free some space on it, then check again."
# The agent's words. The first also stands for other refusals of the helper, so it counts for this
# task type only.
NOT_ALLOWED = "helper: refused: unit, cursor or range not allowed"
BAD_LIST = "the deploy job ended: bad_list"
# The job's words for an end that a new check alone does not change.
ENDS = {"bad_state": BAD_STATE, "not_repaired": NOT_REPAIRED, "disk_full": DISK_FULL}
OLD_SET_UP = "The server's set-up for deploys cannot be read any more: set it up again."
OTHER_ENVIRONMENT = "The server is set up for another environment: set it up again for this one."
OTHER_SERVICE = (
    "The server is set up for another service than this environment's Odoo: set it up again."
)
OTHER_KIND = "The environment was of another kind when the server was set up: set it up again."
CHANGED = "The server changed since it was set up: set it up again."
HIDDEN = "Something is shared under a name that SHISO does not print."


class Odoo(NamedTuple):
    runtime: Any  # the environment's one Odoo service; None with a problem
    problem: str  # why no check can help, known without the server
    server: str = ""  # the server's name, where the problem is about it


def odoo_of(environment: Environment) -> Odoo:
    runtimes = list(planning.serving(environment.pk).select_related("host"))
    if not runtimes:
        known = Resource.objects.filter(environment=environment).exists()
        return Odoo(None, NO_SERVICE if known else NO_SERVER)
    hosts = {r.host_id for r in runtimes}
    if Agent.objects.filter(host_id__in=hosts, revoked_at__isnull=True).count() < len(hosts):
        return Odoo(None, NO_AGENT)
    if len(runtimes) > 1:
        return Odoo(None, SEVERAL)
    return of_runtime(runtimes[0])


def of_runtime(runtime: Any) -> Odoo:
    """The same for one service that is chosen among several."""
    if not Agent.objects.filter(host_id=runtime.host_id, revoked_at__isnull=True).exists():
        return Odoo(None, NO_AGENT)
    if runtime.flavor != "systemd":
        return Odoo(None, DOCKER)
    unit = str(runtime.attributes.get("unit"))
    if ".." in unit or not planning.NAMES["unit"].fullmatch(unit):
        return Odoo(None, BAD_NAME, runtime.host.name)
    return Odoo(runtime, "")


def job_unit(environment_id: int) -> str:
    return f"shiso-job-deploy-e{environment_id}.service"


def request_check(operation: Any, wanted: dict[str, Any]) -> dict[str, Any]:
    """The step that asks the server of the operation's environment. `wanted` (`release`,
    `addons_path` or None) stays with the plan; the agent gets `args` only. It reads, so it takes
    no lease."""
    if len(operation.targets) != 1:
        raise ValidationError(ONE_ENVIRONMENT)
    return check_step(Environment.objects.get(pk=operation.targets[0]["id"]), wanted)


def check_step(environment: Environment, wanted: dict[str, Any]) -> dict[str, Any]:
    """The same step for a plan, which has no operation."""
    odoo = odoo_of(environment)
    if odoo.problem:
        raise ValidationError(odoo.problem)
    return {
        "step_id": "step-1",
        "task_type": TASK,
        "args": {"unit": job_unit(environment.pk)},
        "resource": f"environment:{environment.pk}",
        "host_id": odoo.runtime.host_id,
        "wanted": wanted,
    }


def _is_text(value: Any) -> bool:
    # one printable line: nothing a server says can pass as a line of SHISO's own
    return isinstance(value, str) and len(value) <= MAX_TEXT and value.isprintable()


def _is_list(value: Any) -> bool:
    return isinstance(value, list) and len(value) <= MAX_LIST and all(map(_is_text, value))


def read(output: Any) -> dict[str, Any] | None:
    """The keys of the answer that SHISO knows, or None when it is no answer of the check."""
    result = output.get("result") if isinstance(output, dict) else None
    if result == "busy":
        return {"result": "busy"}
    if result == "refused":
        keys = (*TEXTS, "reason")
        whole = not any(k in output for k in LISTS) and all(_is_text(output.get(k)) for k in keys)
        whole = whole and bool(output["reason"].strip())
        return {"result": result, **{k: output[k] for k in keys}} if whole else None
    if result == "checked":
        return _read_checked(output)
    return None


def _read_checked(output: dict[str, Any]) -> dict[str, Any] | None:
    # the folders can change (then with the file's mark), or the server says why not
    extra = "addons_path_reason" if "addons_path_reason" in output else "odoo_conf_fingerprint"
    whole = (
        "reason" not in output
        and all(_is_text(output.get(k)) for k in (*TEXTS, extra))
        and all(_is_list(output.get(k)) for k in LISTS)
        and RELEASE.fullmatch(output["release"])
        and len(output["shared"]) == len(output["shared_text"])
        # a reason says something, a mark has its form
        and bool(
            output[extra].strip()
            if extra == "addons_path_reason"
            else MARK.fullmatch(output[extra])
        )
    )
    if not whole:
        return None
    kept = {k: output[k] for k in ("result", *TEXTS, *LISTS, extra)}
    if "free_mb" in output:
        if not (isinstance(output["free_mb"], str) and FREE.fullmatch(output["free_mb"])):
            return None
        kept["free_mb"] = output["free_mb"]
    return kept


def problems(answer: dict[str, Any], environment: Environment, unit: str) -> list[str]:
    """Why what the server is set up for is not what SHISO has now."""
    found = []
    if answer["environment"] != str(environment.pk):
        found.append(OTHER_ENVIRONMENT)
    elif answer["service"] != f"systemd:{unit}":
        found.append(OTHER_SERVICE)
    elif answer["environment_kind"] != environment.kind:
        found.append(OTHER_KIND)
    if answer["changed"]:
        found.append(CHANGED)
    return found


def place(entries: Sequence[str], runtime: Any, environment_id: int) -> tuple[list[int], bool]:
    """The other environments that the Odoo's code can reach, and whether it reaches something that
    belongs to none SHISO knows. `entries` are the server's: "service:<unit>", "database:<name>"."""
    found: set[int | None] = set(runtime.certain_environments())
    wanted = {entry.partition(":")[::2] for entry in entries}
    units = [name for kind, name in wanted if kind == "service"]
    databases = [name for kind, name in wanted if kind == "database"]
    here = Resource.objects.filter(host_id=runtime.host_id)
    known: dict[tuple[str, str], list[set[int | None]]] = {}
    # Each judgement costs queries, so only adopted services are judged: an agent can report any
    # number of services, only people adopt them. Another one counts as not placed.
    for service in here.filter(kind="runtime", state="adopted", attributes__unit__in=units):
        key = ("service", service.attributes["unit"])
        known.setdefault(key, []).append(service.certain_environments())
    for database in here.filter(kind="database", name__in=databases):
        known.setdefault(("database", database.name), []).append({database.environment_id})
    for each in known.values():
        found = found.union(*each)
    others = sorted(pk for pk in found if pk is not None and pk != environment_id)
    return others, bool(wanted - known.keys()) or None in found


def _others_names(runtime: Any, environment_id: int) -> tuple[set[str], set[str]]:
    """The names discovery knows on this server: (of this environment, of somebody else)."""
    own: set[str] = set()
    others: set[str] = set()
    for r in Resource.objects.filter(host_id=runtime.host_id):
        mine = r.pk == runtime.pk or r.environment_id == environment_id
        said = [r.attributes.get(k) for k in ("unit", "config_path", "project", "user")]
        names = {r.name, *(str(n or "") for n in (*said, r.status.get("container")))}
        (own if mine else others).update(names - {""})
    return own, others - own - {"root"}  # "runs as root" names nobody


def _foreign_path(path: str, allowed: set[str], release: str) -> bool:
    # below the environment's folder only as a whole plain path: no ":/srv/x" or "../x" in it
    inside = path.startswith(release) and ".." not in path and re.fullmatch(r"[\w./@+-]*", path)
    return path not in allowed and not inside


def said_to_others(text: str, runtime: Any, environment_id: int) -> str:
    """The server's sentence when it names nothing but this environment's own, else `GENERAL`:
    also in doubt, for a unit, database, path or quoted name that SHISO does not know."""
    unit = str(runtime.attributes["unit"])
    conf = str(runtime.attributes.get("config_path") or "")
    own, others = _others_names(runtime, environment_id)
    job = job_unit(environment_id)
    units = set(re.findall(r"[\w@.:\\-]+\.service(?![\w-])", text))
    jobs = set(re.findall(r"shiso-job-[\w-]*\w", text))
    quoted = set(re.findall(r'"([^"]*)"', text)) - {"shiso-agent job allow deploy"}
    listed = re.findall(r"database (\S+) is on the list", text)
    allowed = {conf, conf.rpartition("/")[0], "/etc/odoo", "/full/path/odoo.conf", "/sys/fs/cgroup"}
    paths = {p.rstrip("),:;.\"'") for p in re.findall(r"(?<![\w.])/\S*", text)}
    release = f"/opt/shiso/envs/{environment_id}/"
    foreign = (
        "settings of other programs" in text  # it names somebody else's file by definition
        or "belongs to no Odoo" in text  # and this one somebody else's database or role
        or text.count('"') % 2
        or "..." in text  # the agent cut it, perhaps in the middle of a name
        or units - {unit, job}
        or jobs - {job.removesuffix(".service")}
        or (quoted | set(listed)) - own
        or any(_foreign_path(p, allowed, release) for p in paths)
        or any(
            n in text and re.search(rf"(?<![\w.-]){re.escape(n)}(?![\w-]|\.\w)", text)
            for n in others
        )
    )
    return GENERAL if foreign else text


def keep_check_result(task: AgentTask, output: dict[str, Any]) -> dict[str, Any]:
    """What the operation keeps of the answer, readable by all who see the operation's logs:
    what it says about this environment, and numbers of the others. A "reason" fails the step. It
    answers for the check only: of another step's answer it keeps nothing."""
    if task.type != TASK:
        return {}
    operation = task.operation
    environment = Environment.objects.get(pk=operation.targets[0]["id"])
    answer = read(output)
    if answer is None:
        return {"reason": UNREADABLE}
    if answer["result"] == "busy":
        return {"result": "busy", "reason": BUSY}
    runtime, problem, _server = odoo_of(environment)
    if problem:
        return {"reason": problem}
    if answer["result"] == "refused":
        reason = said_to_others(answer["reason"], runtime, environment.pk)
        return {"result": "refused", "reason": reason}
    unit = str(runtime.attributes["unit"])
    wrong = problems(answer, environment, unit)
    if wrong:  # its folders and mark may be another environment's: none of them is kept
        return {"result": "checked", "problems": wrong}
    shared, unassigned = place(answer["shared"], runtime, environment.pk)
    step = next(e for e in steps.planned(operation) if e["step_id"] == task.step_id)
    kept = {k: answer[k] for k in ("result", *TEXTS, "addons_path")}
    if "addons_path_reason" in answer:
        reason = answer["addons_path_reason"]
        kept["addons_path_reason"] = said_to_others(reason, runtime, environment.pk)
    else:
        kept["odoo_conf_fingerprint"] = answer["odoo_conf_fingerprint"]
    return {
        **kept,
        "shared": shared,
        "unassigned": unassigned,
        "conf": runtime.attributes.get("config_path"),
        "wanted": step["wanted"],
    }


class Readiness(NamedTuple):
    ready: bool
    reasons: list[str]
    shared: list[str]  # whom else the code reaches: the server's words for an administrator
    check_helps: bool  # False: certain without the server, a check changes nothing


def readiness(environment: Environment, repositories: Sequence[str], *, viewer: User) -> Readiness:
    """Whether a deploy to the environment's Odoo can be asked, from what SHISO has stored. The
    caller must have checked that the viewer may see the environment. `repositories` are the
    project's: not read yet, the server itself refuses one that is not on its list."""
    administrator = AuthorityContext.for_user(viewer).is_administrator
    runtime, problem, server = odoo_of(environment)
    if problem:
        if administrator and server:
            problem = f"{problem} {ON_SERVER.format(server)}"
        return Readiness(False, [problem], [], False)
    doubt = runtime.judged()[1]
    if doubt in planning.DOUBTS:  # service control refuses such a service too
        return Readiness(False, [NOT_SURE[doubt]], [], False)
    task = (
        AgentTask.objects.filter(
            type=TASK,
            resource=f"environment:{environment.pk}",
            agent__host_id=runtime.host_id,
            agent__revoked_at__isnull=True,
            operation__target_rows__target_environment=environment,
        )
        .select_related("operation")
        # the check made last; `issued_at` has whole seconds, and one without an answer comes first
        .order_by("-issued_at", "-results__received_at")
        .first()
    )
    answer, reasons = _last_answer(task, environment, runtime, administrator)
    if answer is None or reasons:
        return Readiness(False, reasons, [], True)
    return Readiness(True, [], _shared(answer, environment, runtime, administrator), True)


def no_answer(task: AgentTask | None) -> str:
    """Why the last check brought no answer to read; "" when it did."""
    if task is None:
        return NEVER
    end = task.results.filter(state__in=("succeeded", "failed", "rejected")).first()
    if end is None:
        waiting = timezone.now() < task.expires_at + steps.RESULT_GRACE
        return UNDER_WAY if waiting else DID_NOT_END
    if end.state == "rejected":
        return TOO_OLD if end.error_code == "unsupported_type" else DID_NOT_RUN
    if end.state == "succeeded":
        return LONG_AGO if end.output is None else ""
    message = str((end.output or {}).get("message"))
    if NOT_ALLOWED in message:
        return NOT_SET_UP
    if BAD_LIST in message:
        return OLD_SET_UP
    ends = (said for word, said in ENDS.items() if f"the deploy job ended: {word}" in message)
    return next(ends, DID_NOT_END)


def _last_answer(
    task: AgentTask | None, environment: Environment, runtime: Any, administrator: bool
) -> tuple[dict[str, Any] | None, list[str]]:
    if reason := no_answer(task):
        return None, [reason]
    assert task is not None
    answer = read(task.results.get(state="succeeded").output)
    if answer is None:
        return None, [UNREADABLE]
    if answer["result"] == "busy":
        return None, [BUSY]
    if answer["result"] == "refused":
        return None, [answer["reason"] if administrator else _kept_reason(task)]
    return answer, problems(answer, environment, str(runtime.attributes["unit"]))


def _kept_reason(task: AgentTask) -> str:
    """The sentence the operation kept when the answer came: judged once, with what was known."""
    result = task.operation.result or {}
    entry = result["steps"].get(task.step_id, {}) if "steps" in result else result
    return str((entry.get("output") or {}).get("reason") or GENERAL)


def _printable(entry: str) -> bool:
    kind, _, name = entry.partition(":")
    pattern = {"service": planning.NAMES["unit"], "database": DATABASE}.get(kind)
    return entry == "unknown" or bool(pattern and pattern.fullmatch(name))


def _shared(
    answer: dict[str, Any], environment: Environment, runtime: Any, administrator: bool
) -> list[str]:
    # SHISO's own knowledge counts even when the server names nobody
    others, unassigned = place(answer["shared"], runtime, environment.pk)
    counted = [f"This Odoo shares with other environments: {len(others)}."] if others else []
    said = counted
    if administrator and answer["shared"]:
        pairs = zip(answer["shared"], answer["shared_text"], strict=True)
        said = [text if _printable(entry) else HIDDEN for entry, text in pairs]
    return [*said, UNPLACED] if unassigned else said


def serves_two_clients(environment_ids: set[int | None]) -> bool:
    """Whether what a service serves (`Resource.judged`) belongs to more than one client."""
    served = Environment.objects.filter(pk__in=[e for e in environment_ids if e])
    return served.values("client").distinct().count() > 1
