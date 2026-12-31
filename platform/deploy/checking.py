"""A check as it runs: what the server is asked next, and the plan once it has answered. Each
question is chosen from the answers that are stored, so asking twice gives the same."""

import functools
import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from django.db import transaction
from django.utils import timezone

from base.configuration.values import settings_value
from deploy import planning
from deploy.models import Deployment
from discovery.capabilities import effective_value
from fleet.agents import steps
from fleet.agents.models import AgentTask, AgentTaskResult
from fleet.operations import services as operations
from fleet.operations.models import Operation
from server_config import services as server_config
from source import compare
from source.git_client import GitServiceError

FACTS = "core.deploy.facts"
MODULES, OWN = "modules", "own_modules"
PLAN_STORED = "plan_stored"  # in the operation's result
MOST_RESTARTS, MOST_QUESTIONS = 3, 500
# Of whole pages; every question full, a page of the facts job holds 40 KiB of entries.
MOST_READ = MOST_QUESTIONS * 40 * 1024
# A server that answers each question just in time would hold its place for days.
LONGEST_CHECK = timedelta(hours=1)

DID_NOT_END = "The check did not finish. Check again."
SET_UP_AGAIN = "The server's set-up cannot answer this yet: set it up again."
NOT_ANSWERED = "The server could not read what its Odoo has. Check again."
BUSY = "Another job works on this environment now. Check again when it has ended."
REFUSED = (
    "The server refused to read what its Odoo has. If its database server has another address now, "
    "run sudo shiso-agent job allow databases --environment {} there and set the environment up "
    "again. It also refuses a module or folder that SHISO cannot use."
)
UNSTABLE = "The list of modules changed while SHISO read it. Check again."
TOO_LONG = "The server's list of modules is longer than SHISO reads."
NO_CODE = "SHISO cannot read the code now. Check again."
NOT_THE_SCAN = "The server runs Odoo {}, the last scan saw {}. Scan the server again."
TOO_OLD = "The check took longer than one hour. Check again."
REPLACED = "A later check took the place of this one."


class Failed(Exception):
    """The check cannot go on; the text is for a person."""


@dataclass
class Answers:
    """What the pages said so far, and what is left to ask ("" when nothing is)."""

    question: str = MODULES
    after: str = ""  # where the next page begins
    version: str = ""
    folders: list[str] = field(default_factory=list)
    may_copy: bool = False
    modules: list[str] = field(default_factory=list)
    own: list[str] = field(default_factory=list)
    read: int = 0  # characters of the entries of all pages


def _texts(value: Any) -> list[str]:
    if not isinstance(value, list) or not all(
        isinstance(v, str) and v.isprintable() for v in value
    ):
        raise Failed(NOT_ANSWERED)
    return value


def _page(task: AgentTask, environment_id: int) -> dict[str, Any]:
    """One answer, with the form of docs/protocol/agent-v1.md E.11."""
    result = task.results.filter(state__in=("succeeded", "failed", "rejected")).first()
    if result is None or result.state != "succeeded" or not isinstance(result.output, dict):
        refused = result and "job_not_allowed" in json.dumps([result.error_code, result.output])
        raise Failed(SET_UP_AGAIN if refused else NOT_ANSWERED)
    output: dict[str, Any] = result.output
    if output.get("result") == "busy":
        raise Failed(BUSY)
    if output.get("result") == "refused":  # its reason is Odoo's user's word
        raise Failed(REFUSED.format(environment_id))
    texts = ("environment", "version", "fingerprint")
    if output.get("result") != "facts" or not all(isinstance(output.get(k), str) for k in texts):
        raise Failed(NOT_ANSWERED)
    if output["environment"] != str(environment_id):
        raise Failed(SET_UP_AGAIN)
    return output


def _take(answers: Answers, page: dict[str, Any]) -> None:
    names = _texts(page.get("modules"))
    version = page["version"]
    if not (version and planning.VERSION.fullmatch(version)):
        raise Failed(NOT_ANSWERED)
    # all of it is decoded again for each question, also under keys that SHISO does not know
    answers.read += len(json.dumps(page))
    if answers.read > MOST_READ:
        raise Failed(TOO_LONG)
    if answers.question == MODULES:
        if not answers.after:
            answers.folders = _texts(page.get("folders"))
            if not all(folder.startswith("/") for folder in answers.folders):
                raise Failed(NOT_ANSWERED)
            answers.may_copy = page.get("may_copy") == "yes"
        answers.version = version
        answers.modules += names
    else:
        answers.own += names


def _following(page: dict[str, Any], after: str) -> str:
    """Where the next page begins, "" at the end: in the server's own form, and always further."""
    following = page.get("next", "")
    if following == "":
        return ""
    if not (
        isinstance(following, str) and planning.PAGE_FROM.fullmatch(following) and following > after
    ):
        raise Failed(NOT_ANSWERED)
    return following


def read(tasks: list[AgentTask], environment_id: int) -> Answers:
    """The questions' answers in their order."""
    answers, fingerprint, restarts = Answers(), "", 0
    for task in tasks:
        page = _page(task, environment_id)
        if fingerprint and page["fingerprint"] != fingerprint:
            restarts, fingerprint, answers.after = restarts + 1, "", ""
            (answers.modules if answers.question == MODULES else answers.own).clear()
            if restarts > MOST_RESTARTS:
                raise Failed(UNSTABLE)
            continue
        _take(answers, page)
        fingerprint, answers.after = page["fingerprint"], _following(page, answers.after)
        if not answers.after:
            fingerprint = ""
            answers.question = OWN if answers.question == MODULES else ""
    if answers.question and len(tasks) >= MOST_QUESTIONS:
        raise Failed(TOO_LONG)
    return answers


def deployment_of(operation: Operation) -> Deployment | None:
    """The deployment that waits for this check; None when a later one was asked for."""
    return (
        Deployment.objects.select_related("environment__project", "commit__repository")
        .defer("plan", "ticks")  # large, and no step of a check reads them
        .filter(operation=operation)
        .first()
    )


def _checked(operation: Operation) -> dict[str, Any]:
    """What the operation kept of the server check; Failed when it says no."""
    task = AgentTask.objects.filter(operation=operation, type=server_config.TASK).first()
    kept = (operation.result or {}).get("output", {})
    if reason := kept.get("reason") or "; ".join(kept.get("problems", [])):
        raise Failed(str(reason))
    # nothing kept: the answer came after SHISO had given up on it
    if task is None or not kept or task.state != AgentTask.State.SUCCEEDED:
        raise Failed(server_config.no_answer(task) or DID_NOT_END)
    # The free disk is for the plan only, so the operation does not keep it.
    said = server_config.read(task.results.get(state="succeeded").output) or {}
    return {**kept, **{k: v for k, v in said.items() if k == "free_mb"}}


def _questions(operation: Operation) -> list[AgentTask]:
    tasks = AgentTask.objects.select_related("agent").filter(operation=operation, type=FACTS)
    return sorted(tasks, key=lambda task: int(task.step_id.rpartition("-")[2]))


def _too_old(operation: Operation) -> bool:
    return timezone.now() - operation.created_at > LONGEST_CHECK


@functools.lru_cache(maxsize=64)
def _left_open(operation: Operation, last: Any, environment_id: int) -> tuple[str, str]:
    """(the question, where its page begins) after the answers up to the task `last`. Kept, so
    that the pages are read once for each question: a stored answer does not change."""
    answers = read(_questions(operation), environment_id)
    return answers.question, answers.after


def _question_after(
    operation: Operation, environment_id: int, tasks: list[AgentTask]
) -> dict[str, Any] | None:
    """The step that asks what these answers leave open; None when everything is known."""
    _checked(operation)
    last = tasks[-1].pk if tasks else None
    question, after = _left_open(operation, last, environment_id)
    if not question:
        return None
    args = {
        "unit": f"shiso-job-facts-e{environment_id}.service",
        "question": question,
        **({"from": after} if after else {}),
    }
    first = steps.planned(operation)[0]
    return {
        "step_id": f"facts-{len(tasks) + 1}",
        "task_type": FACTS,
        "args": args,
        "resource": first["resource"],
        "host_id": first["host_id"],
    }


def next_step(operation: Operation) -> dict[str, Any]:
    """{"step": the next question}, {"failed": why} or {} when everything is known."""
    deployment = deployment_of(operation)
    if deployment is None:
        return {}
    try:
        step = _question_after(operation, deployment.environment_id, _questions(operation))
    except Failed as error:
        return {"failed": str(error)}
    if step is None:
        return {}
    if _too_old(operation):
        return {"failed": TOO_OLD}
    return {"step": step}


def steps_of(operation: Operation) -> list[dict[str, Any]]:
    """`Action.steps`: the plan's check of the server, the questions already asked and the one the
    answers lead to. Not by the deployment or the age: a step just decided stays one."""
    # as the database has it: the caller's object can be older than what the server's answer left
    operation = Operation.objects.get(pk=operation.pk)
    tasks = _questions(operation)
    asked = [
        {
            "step_id": task.step_id,
            "task_type": task.type,
            "args": task.args,
            "resource": task.resource,
            "host_id": task.agent.host_id,
        }
        for task in tasks
    ]
    try:
        following = _question_after(operation, int(operation.targets[0]["id"]), tasks)
    except Failed:
        following = None
    return [*steps.planned(operation), *asked, *([following] if following else [])]


def _found(deployment: Deployment, kept: dict[str, Any], answers: Answers) -> planning.Found:
    """Asks the Git service, so only the worker may call this."""
    environment, commit = deployment.environment, deployment.commit
    if commit is None:
        raise Failed(NO_CODE)
    runtime = server_config.odoo_of(environment).runtime
    seen = effective_value(runtime, "version") if runtime else "unknown"
    # A scan's version is the agent's word too: one without a version's form tells nothing.
    known = seen != "unknown" and planning.VERSION.fullmatch(seen)
    if known and seen.split(".")[0] != answers.version.split(".")[0]:
        raise Failed(NOT_THE_SCAN.format(answers.version, seen))
    try:
        # The running commit is not known before the first deploy.
        comparison = compare.compare(None, commit)
        deployment.content_number = compare.content_number(commit)
        addons = compare.addons_folders(commit)
    except (compare.NoNumber, GitServiceError) as error:
        raise Failed(NO_CODE) from error
    modules = commit.modules.filter(hidden=False)
    server = {key: kept[key] for key in ("release", "addons_path", "conf", "shared", "unassigned")}
    server["wanted_release"] = deployment.commit_number
    if "addons_path_reason" in kept:
        server["addons_path_reason"] = kept["addons_path_reason"]
    return planning.Found(
        environment_id=environment.pk,
        odoo_version=answers.version,
        installed=planning.read_installed(answers.modules, answers.folders),
        folders=answers.folders,
        own=planning.read_names(answers.own),
        comparison=comparison,
        repo={m.name: planning.RepoModule(m.version, m.depends) for m in modules},
        addons=addons,
        server=server,
        mode=str(settings_value("deploy.modules", environment.project)),
        may_copy=answers.may_copy,
        free_mb=int(kept["free_mb"]) if "free_mb" in kept else None,
    )


def _digest(plan: dict[str, Any], mark: str) -> str:
    """Of everything that makes it another plan; the free disk changes by itself."""
    same = {key: value for key, value in plan.items() if key not in ("free_mb", "remarks")}
    return hashlib.sha256(json.dumps([same, mark], sort_keys=True).encode()).hexdigest()


def complete(operation: Operation) -> bool:
    """`Action.complete`: the plan of this check is stored, so every question was answered."""
    return bool((operation.result or {}).get(PLAN_STORED))


def close(operation: Operation) -> str:
    """Store the plan; why not, when it cannot be made."""
    deployment = deployment_of(operation)
    if deployment is None:
        return REPLACED
    try:
        kept = _checked(operation)
        answers = read(_questions(operation), deployment.environment_id)
        if answers.question:
            raise Failed(TOO_OLD if _too_old(operation) else DID_NOT_END)
        plan = planning.build(_found(deployment, kept, answers))
    except (Failed, planning.Refused) as error:
        _store(operation, deployment, state=Deployment.State.FAILED, failure=str(error))
        return str(error)
    mark = kept.get("odoo_conf_fingerprint", "")
    digest = _digest(plan, mark)
    with transaction.atomic():
        running = Operation.objects.select_for_update().get(pk=operation.pk)
        stored = _store(
            operation,
            deployment,
            state=Deployment.State.READY,
            failure="",
            plan=plan,
            plan_digest=digest,
            plan_version=deployment.plan_version + (digest != deployment.plan_digest),
            conf_fingerprint=mark,
            content_number=deployment.content_number,
            checked_at=_answered_at(operation),  # of this plan; a failed check keeps the last one's
        )
        if not stored:
            return REPLACED
        running.result = {**(running.result or {}), PLAN_STORED: True}
        running.save(update_fields=["result", "updated_at"])
    return ""


def _answered_at(operation: Operation) -> datetime:
    """When the server said what the plan is made of: its answer to the check, the first one."""
    return AgentTaskResult.objects.get(
        task__operation=operation, task__type=server_config.TASK, state="succeeded"
    ).received_at


def _store(operation: Operation, deployment: Deployment, **values: Any) -> int:
    """Only while this check is still the one asked for last; how many rows it wrote."""
    return Deployment.objects.filter(pk=deployment.pk, operation=operation).update(**values)


def follow(operation: Operation) -> None:
    """Keep the deployment with its check, in the transaction that saved the operation. Of two
    checks the one asked for later counts, whichever answers first."""
    if operation.state == Operation.State.QUEUED:
        number = operations.latest_revision(operation).content["arguments"]["deployment"]
        with transaction.atomic():
            deployment = Deployment.objects.select_for_update().get(pk=number)
            current = deployment.operation
            if current is None or current.created_at <= operation.created_at:
                deployment.operation, deployment.failure = operation, ""
                deployment.state = Deployment.State.CHECKING
                deployment.save(update_fields=["operation", "failure", "state"])
    elif operation.state in (*operations.TERMINAL, Operation.State.NEEDS_ATTENTION):
        Deployment.objects.filter(operation=operation, state=Deployment.State.CHECKING).update(
            state=Deployment.State.FAILED, failure=DID_NOT_END
        )
