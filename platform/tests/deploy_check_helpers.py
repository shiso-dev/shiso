"""One server with the Odoo of one environment and the Odoo of another client, and a check that runs
as the workflow runs it: task, agent's answer, verdict, end of the operation."""

import uuid
from datetime import timedelta
from typing import Any

from django.utils import timezone

from base.accounts.models import Grant, Role, User
from base.runner import errors
from base.tenancy.models import Environment
from base.tests.invitations_grants_helpers import make_user
from base.view_engine.registry import declarations
from discovery.models import Resource
from discovery.tests.discovery_adoption_helpers import Ctx, res
from fleet.agents import protocol, steps
from fleet.agents.models import AgentTask
from fleet.agents.tasks import record_result
from fleet.operations import actions, services
from fleet.operations.actions import Action
from fleet.operations.models import Operation, PlanRevision
from server_config import services as server_config
from workflows import activities

KEY = "test.deploy_check"
REPOSITORIES = ["git@git.example.com:acme/odoo.git"]
MARK = "c0ffee" * 10 + "1234"  # the server's mark of odoo.conf, 64 hex digits
BEFORE = ["/opt/acme/enterprise", "/opt/acme/odoo/odoo/addons", "/opt/acme/custom"]
RELEASE = "20261224-120000"
STEP_KEYS = ("step_id", "task_type", "args", "resource", "host_id")
OTHER_SERVICE = "odoo19.service"  # the other client's Odoo, on the same server
OTHER_DATABASE = "beta_prod"
# what the agent says on a server where the deploy job was not allowed: the helper refuses to read
# its journal (agent/internal/helper/logs.go)
NOT_SET_UP = "helper: refused: unit, cursor or range not allowed"


def keep_the_connection(monkeypatch: Any) -> None:
    """An activity closes stale connections around itself, which a test inside its transaction
    cannot do."""
    for module in (errors, activities):
        monkeypatch.setattr(module, "close_old_connections", lambda: None)


class World:
    def __init__(self, monkeypatch: Any) -> None:
        self.monkeypatch = monkeypatch
        keep_the_connection(monkeypatch)
        declarations()  # loaded once a process: before a made-up action, or it stays in the views
        self.c = Ctx()
        self.env, self.other = self.c.env_a, self.c.env_b
        self.admin = self.c.admin
        for database, environment in (
            ("acme_prod", self.env),
            ("acme_main", self.other),
            ("acme_staging", self.other),
            (OTHER_DATABASE, self.other),
        ):
            self.adopt("database", database, environment)
        self.adopt("runtime", "odoo18.service")
        self.adopt("runtime", OTHER_SERVICE)
        # its settings name its database: without `db_name` nobody could tell whose it is
        other = Resource.objects.get(kind="runtime", name=OTHER_SERVICE)
        assert other.relations_out.filter(kind="uses_server").update(basis="local") == 1
        from fleet.tests.agents_helpers import make_agent

        self.agent = make_agent(host=self.c.host)[0]

    def adopt(self, kind: str, name: str, environment: Environment | None = None) -> None:
        body = {"environment": environment.pk} if environment else None
        done = self.c.post(self.c.admin_api, res(kind, name), "accept", body)
        assert done.status_code == 200, done.content

    def change(self, service: str = "odoo18.service", /, **fields: Any) -> None:
        assert Resource.objects.filter(kind="runtime", name=service).update(**fields) == 1

    def developer(self) -> User:
        """Sees the logs of the environment and nothing of the other client."""
        user = make_user("developer-a")
        Grant.objects.get_or_create(
            user=user, role=Role.objects.get(key="developer"), client=self.c.a
        )
        return user

    def answer(self, **changes: Any) -> dict[str, Any]:
        """What the agent sends for a server that is set up: every value a text, as Go sends it."""
        return {
            "result": "checked", "environment": str(self.env.pk),
            "environment_kind": self.env.kind, "service": "systemd:odoo18.service",
            "release": "", "changed": [], "shared": [], "shared_text": [],
            "addons_path": list(BEFORE), "addons_path_ignored": [],
            "odoo_conf_fingerprint": MARK, **changes,
        }  # fmt: skip

    def refused(self, reason: str, **changes: Any) -> dict[str, Any]:
        keys = ("environment", "environment_kind", "service", "release")
        return {
            "result": "refused", "reason": reason,
            **{k: self.answer()[k] for k in keys}, **changes,
        }  # fmt: skip

    def wanted(self, *, addons: bool = True) -> dict[str, Any]:
        current = f"/opt/shiso/envs/{self.env.pk}/current/code"
        return {"release": RELEASE, "addons_path": [current, *BEFORE] if addons else None}

    def check(
        self,
        output: dict[str, Any] | None = None,
        *,
        state: str = "succeeded",
        error: str | None = None,
        environment: Environment | None = None,
        wanted: dict[str, Any] | None = None,
        silent: bool = False,
        valid: bool = True,
    ) -> tuple[Operation, dict[str, str]]:
        """One check to its end. `output` None with "succeeded": the server is set up. `silent`: the
        agent fetched the task and never answered. `valid` False: an answer outside the protocol's
        own limits."""
        environment = environment or self.env
        operation = take(self, environment)
        step = step_of(self, operation, wanted or self.wanted())
        content = {
            **services.latest_revision(operation).content,
            "effects": [{"effect": "agent_task", **step}],
        }
        PlanRevision.objects.create(
            operation=operation, number=2, content=content, digest=services.sha256_hex(content)
        )
        given = {key: step[key] for key in STEP_KEYS}
        task = steps.ensure_task(operation, **given)
        if silent:
            then = timezone.now() - timedelta(hours=1)
            AgentTask.objects.filter(pk=task.pk).update(
                last_offered_at=then, issued_at=then - timedelta(hours=1), expires_at=then
            )
        else:
            if output is None and state == "succeeded":
                output = self.answer()
            report(task, state, output, error, valid=valid)
        verdict = activities.run_agent_task(str(operation.pk), **given)
        if verdict["outcome"] != "needs_attention":
            activities.finish(str(operation.pk), verdict["outcome"], verdict["reason"])
        operation.refresh_from_db()
        return operation, verdict

    def readiness(self, viewer: User | None = None, environment: Environment | None = None) -> Any:
        return server_config.readiness(
            environment or self.env, REPOSITORIES, viewer=viewer or self.admin
        )


def take(world: World, environment: Environment) -> Operation:
    """An operation around the check, of a test's own action (deploy brings the real one). It names
    SHISO's function for what it keeps of the answer."""
    keep = getattr(server_config, "keep_check_result", None)
    action = Action(
        title="Check test", version=1, validate=lambda a: a,
        plan=lambda targets, arguments, viewer: [], requires_approval=False,
        target_types=frozenset({"environment"}), **({"keep_result": keep} if keep else {}),
    )  # fmt: skip
    world.monkeypatch.setitem(actions.ACTIONS, KEY, action)
    operation, _ = services.create_operation(
        world.admin, action_type=KEY, action_version=1, arguments={},
        idempotency_key=uuid.uuid4().hex,
        targets=[{"type": "environment", "id": environment.pk}],
    )  # fmt: skip
    activities.begin_execution(str(operation.pk), 0, 0)
    operation.refresh_from_db()
    return operation


def step_of(world: World, operation: Operation, wanted: dict[str, Any]) -> dict[str, Any]:
    """`request_check`'s step. Without that function, the same step written by hand, so that each
    test fails on the behaviour it is about; `test_the_check_is_one_reading_step` asks for it."""
    make = getattr(server_config, "request_check", None)
    if make is not None:
        return dict(make(operation, wanted))
    environment = operation.targets[0]["id"]
    return {
        "step_id": "step-1", "task_type": "core.deploy.check",
        "args": {"unit": f"shiso-job-deploy-e{environment}.service"},
        "resource": f"environment:{environment}", "host_id": world.c.host.pk,
    }  # fmt: skip


def report(
    task: AgentTask, state: str, output: Any, error: str | None, *, valid: bool = True
) -> None:
    states = ["rejected"] if state == "rejected" else ["accepted", "started", state]
    for seq, said in enumerate(states, start=1):
        last = said == state
        body = {
            "task_id": str(task.pk), "state": said, "output": output if last else None,
            "error_code": error if last else None, "journal_seq": seq,
        }  # fmt: skip
        if valid:
            assert protocol.schema_problem("task-result.json", body) is None, body
        record_result(task.agent, str(task.pk), body)


def failed(message: str) -> dict[str, Any]:
    """The arguments of `check` for a task that ended as the agent's error."""
    return {"state": "failed", "error": "execution_error", "output": {"message": message}}
