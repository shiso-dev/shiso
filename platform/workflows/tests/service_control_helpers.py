"""Helpers for the service-control tests (M06-7): an adopted Odoo service and what it serves."""

from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from base.runner import errors
from base.tenancy.models import Environment
from discovery.models import Relation, Resource, Scan
from fleet.agents.models import AgentTask, Host
from fleet.agents.tasks import record_result
from fleet.tests.agents_helpers import make_host, make_operation
from workflows import activities


@pytest.fixture(autouse=True)
def one_connection(monkeypatch):
    """Activities close stale connections around themselves; a test's transaction needs its own."""
    for module in (errors, activities):
        monkeypatch.setattr(module, "close_old_connections", lambda: None)


def make_runtime(
    host: Host, unit: str, envs: list[Environment], isolation: str | None = None, flavor="systemd"
) -> Resource:
    """An adopted runtime serving one database per environment. `isolation` is what the last scan
    derived (needs_separation when more than one environment)."""
    scan = Scan.objects.create(operation=make_operation(), host=host)
    now = timezone.now()

    def resource(kind: str, name: str, **kw: Any) -> Resource:
        return Resource.objects.create(
            kind=kind, identity=f"h{host.pk}:{kind}:{name}", name=name, host=host, state="adopted",
            first_seen=now, last_seen=now, first_scan=scan, last_scan=scan, **kw,
        )  # fmt: skip

    members = [{"environment": e.pk, "project": e.project_id, "client": e.client_id} for e in envs]
    runtime = resource(
        "runtime", unit, flavor=flavor, attributes={"unit": unit},
        derived={"isolation": isolation or ("own" if len(envs) == 1 else "needs_separation"),
                 "members": members},
    )  # fmt: skip
    for env in envs:
        name = f"db-{env.name}"  # a second service may serve the same database
        db = Resource.objects.filter(host=host, kind="database", name=name).first()
        db = db or resource("database", name, environment=env)
        Relation.objects.create(kind="serves", source=runtime, target=db, basis="t", last_scan=scan)
    # how a scan knows the PostgreSQL server: the unit's own server, or a service of the project
    place = Resource.objects.filter(host=host, kind="postgres_server").first()
    place = place or resource("postgres_server", "pg")
    basis = "local" if flavor == "systemd" else "compose_service"
    Relation.objects.create(
        kind="uses_server", source=runtime, target=place, basis=basis, last_scan=scan
    )
    return runtime


def verb_op(user, verb: str, targets: list[dict[str, Any]], arguments=None, key="k"):
    from fleet.operations import services

    return services.create_operation(
        user, action_type=f"core.service.{verb}", action_version=1, targets=targets,
        arguments=arguments or {}, idempotency_key=key,
    )[0]  # fmt: skip


STOPPED = {"active": False, "settled": True, "state": "inactive/dead", "since": "t1"}
RUNNING = {"active": True, "settled": True, "state": "active/running", "since": "t2"}


def report(
    task: AgentTask,
    state: str = "succeeded",
    error_code: str | None = None,
    failed_output: dict[str, Any] | None = None,
) -> None:
    """What the agent says about a service task, from accepted to `state`."""
    after = STOPPED if task.type == "core.service.stop" else RUNNING
    if "container" in task.args:
        after = {**after, "state": "exited" if after is STOPPED else "running"}
    name = task.args.get("unit") or task.args["container"]
    output = {"action": task.type.rpartition(".")[2], "target": name, "after": after}
    outputs = {"succeeded": output, "failed": failed_output}
    for seq, word in enumerate(("accepted", "started", state), start=1):
        if state == "rejected" and word == "started":
            continue  # a refusal comes before the start
        record_result(
            task.agent, str(task.pk),
            {"task_id": str(task.pk), "state": word, "journal_seq": seq,
             "output": outputs.get(word),
             "error_code": error_code if word == state else None},
        )  # fmt: skip
    AgentTask.objects.filter(pk=task.pk).update(last_offered_at=timezone.now())


def host() -> Host:
    return make_host(enrolled=True)


LEASE_TTL = timedelta(minutes=5)
