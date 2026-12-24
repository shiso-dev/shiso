"""A server with an adopted Odoo, and the agent played by the test."""

from typing import Any

from django.utils import timezone

from base.view_engine.registry import declarations
from discovery.models import Relation, Resource
from fleet.agents import steps
from fleet.agents.models import AgentTask, Host
from fleet.operations import services
from fleet.operations.models import Operation
from fleet.tests.agents_helpers import make_agent
from workflows import activities
from workflows.tests.long_job_helpers import RUN, answer, started
from workflows.tests.service_control_helpers import host, make_runtime

KEY = "backup.backup.take"
SHA = "c" * 64
# The day only: these names are in the ids of tests, which are the same in each worker.
NOON = timezone.now().replace(hour=12, minute=0, second=0, microsecond=0)


def named(tail: str) -> str:
    """The name of a backup of today, on its server."""
    return f"{NOON:%Y%m%dT%H%M%SZ}-{tail}"


NAME, OLDER = named("abcdefgh"), named("older222")


def not_allowed(word: str = "job_not_allowed") -> dict[str, Any]:
    """The agent's answer to a start that the server does not allow."""
    said = "the job is not allowed on this server, or belongs to another service than the task's"
    return {"message": said, "error": word}


def odoo(envs: list[Any], unit: str = "odoo.service", on: Host | None = None) -> Resource:
    """An adopted Odoo service with one database for each environment."""
    declarations()  # the views are loaded before a test changes anything
    where = on or host()
    if on is None:
        make_agent(host=where)
    runtime = make_runtime(where, unit, envs)
    runtime.attributes |= {
        "version": {"value": "17.0"}, "addons_path": "/opt/odoo/addons"
    }  # fmt: skip
    runtime.save()
    return runtime


def database(env: Any) -> Resource:
    return Resource.objects.get(kind="database", environment=env)


def second_database(env: Any) -> Resource:
    first = database(env)
    runtime = Resource.objects.get(kind="runtime")
    scan = first.last_scan
    now = timezone.now()
    db = Resource.objects.create(
        kind="database", identity="second", name="second", host=first.host, state="adopted",
        first_seen=now, last_seen=now, first_scan=scan, last_scan=scan, environment=env,
    )  # fmt: skip
    Relation.objects.create(kind="serves", source=runtime, target=db, basis="t", last_scan=scan)
    return db


def effects(operation: Operation) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = operation.plan_revisions.get().content["effects"]
    return found


def _start(operation: Operation, step: dict[str, Any]) -> dict[str, Any]:
    return {k: step[k] for k in ("step_id", "task_type", "args", "resource", "host_id")}


def looks(operation: Operation, step: dict[str, Any]) -> list[AgentTask]:
    """The start is given out, and with it the question about runs in between."""
    steps.ensure_task(operation, **_start(operation, step))
    asked = f"{step['step_id']}.before."
    return list(AgentTask.objects.filter(operation=operation, step_id__startswith=asked))


def take(user: Any, env: Any, key: str = "k", arguments: Any = None) -> Operation:
    return services.create_operation(
        user, action_type=KEY, action_version=1, arguments=arguments or {}, idempotency_key=key,
        targets=[{"type": "environment", "id": env.pk}],
    )[0]  # fmt: skip


def body(env: Any) -> dict[str, Any]:
    return {
        "action_type": KEY, "action_version": 1, "arguments": {},
        "targets": [{"type": "environment", "id": env.pk}],
    }  # fmt: skip


def begin(operation: Operation) -> list[dict[str, Any]]:
    """What the workflow does first: the operation runs, and its steps are planned again."""
    activities.begin_execution(str(operation.pk), 0, 0)
    planned: Any = activities.run_action(str(operation.pk))
    return list(planned.get("steps", [planned]))


def start(
    operation: Operation, step: dict[str, Any], output: Any = None, error: Any = None,
    silent: bool = False,
) -> dict[str, str]:  # fmt: skip
    """The start is given and answered; before it, unless `silent`, the open question about runs in
    between: nobody ran the job."""
    given = _start(operation, step)
    for look in looks(operation, step):
        if look.state == AgentTask.State.PENDING and not silent:
            answer(look, failed("ended_without_result", look.args["invocation_id"]))
    task = steps.ensure_task(operation, **given)
    answer(task, output or (None if error else started()), error)
    return activities.run_agent_task(str(operation.pk), **given)


def end(operation: Operation, output: Any, step: str = "step-1") -> dict[str, str]:
    """The next question about the job is asked and answered."""
    activities.watch_job(str(operation.pk), step, False)
    task = (
        AgentTask.objects.filter(operation=operation, step_id__startswith=f"{step}.ask-")
        .order_by("-issued_at", "-step_id")
        .first()
    )
    assert task is not None
    answer(task, output)
    said: dict[str, str] = activities.watch_job(str(operation.pk), step, False)
    return said


def finished(run: str = RUN, name: str = NAME, **more: Any) -> dict[str, Any]:
    return {
        "state": "done", "invocation_id": run, "cursor": "s=1;i=9", "complete": True, "files": 3,
        "bytes": 2048, "attempt": 1, "backup": name, "manifest_sha256": SHA, **more,
    }  # fmt: skip


def not_complete(run: str = RUN, name: str = NAME, **more: Any) -> dict[str, Any]:
    return finished(
        run, f"{name}.not-complete", state="not_complete", complete=False, **{"missing": 2, **more}
    )


def failed(error: str, run: str = RUN, **more: Any) -> dict[str, Any]:
    return {"state": "failed", "invocation_id": run, "cursor": "s=1;i=9", "error": error, **more}


def whole(
    user: Any, env: Any, output: Any = None, key: str = "k", run: str = RUN
) -> Operation:  # fmt: skip
    """One backup from the request to its end, as the workflow runs it."""
    operation = take(user, env, key)
    step = begin(operation)[0]
    assert start(operation, step, started(run))["outcome"] == "succeeded"
    verdict = end(operation, output or finished(run))
    activities.finish(str(operation.pk), verdict["outcome"], verdict["reason"])
    operation.refresh_from_db()
    return operation
