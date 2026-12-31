"""The check of a deploy as it runs: the rights, the operation, the server's answers, the plan."""

import json
import uuid
from collections.abc import Callable
from typing import Any

import pytest
from django.utils import timezone

from base.accounts.models import Grant, Role, RoleCapability, User
from base.audit.models import AuditEvent
from base.tenancy.models import Environment
from base.tests.invitations_grants_helpers import api_as, make_user
from discovery.models import Resource
from fleet.agents import steps
from fleet.operations.models import Operation
from source.compare import Comparison
from source.models import Commit, CommitModule, Repository

from .deploy_check_helpers import (
    BEFORE,
    MARK,
    NOT_SET_UP,
    STEP_KEYS,
    World,
    report,
)

pytestmark = pytest.mark.django_db
URL = "/api/v1/models/deploy.deployment"
VERSION = "18.0+e-20260924"
ODOO, CUSTOM = BEFORE[1], BEFORE[2]


class Deploys(World):
    def __init__(self, monkeypatch: Any) -> None:
        super().__init__(monkeypatch)
        from deploy import jobs
        from source import compare

        self.jobs = jobs
        monkeypatch.setattr(jobs, "close_old_connections", lambda: None, raising=False)
        self.comparison = Comparison("First deploy.", [], [], [], [], True)
        monkeypatch.setattr(compare, "compare", lambda old, new: self.comparison)
        monkeypatch.setattr(compare, "content_number", lambda commit: "c" * 64)
        self.commit = self.commit_of(self.env.project, "a" * 40)

    def commit_of(self, project: Any, number: str, state: str = "ready") -> Commit:
        repository, _ = Repository.objects.get_or_create(
            project=project,
            use="main",
            defaults={
                "address": "git@git.example.com:acme/odoo.git",
                "host": "git.example.com",
                "path": f"acme/odoo{project.pk}",
            },
        )
        commit = Commit.objects.create(
            repository=repository,
            number=number,
            title="Fix VAT rounding",
            committed_at=timezone.now(),
            state=state,
        )
        CommitModule.objects.create(
            commit=commit,
            folder="addons/shop",
            name="shop",
            position=0,
            version="1.0",
            depends=["base"],
            manifest="__manifest__.py",
        )
        return commit

    def person(self, role: str, client: Any = None) -> User:
        user = make_user(f"{role}-{(client or self.c.a).pk}")
        Grant.objects.get_or_create(
            user=user, role=Role.objects.get(key=role), client=client or self.c.a
        )
        return user

    def ask(self, user: User, environment: Any = None, commit: Any = None, **more: Any) -> Any:
        body = {
            "environment": (environment or self.env).pk,
            "commit": (commit or self.commit).pk,
            **more,
        }
        return api_as(user).post(URL, body, format="json")

    def facts(self, modules: list[str] | None = None, **changes: Any) -> dict[str, Any]:
        return {
            "result": "facts",
            "environment": str(self.env.pk),
            "version": VERSION,
            "fingerprint": "f" * 64,
            "folders": [ODOO, CUSTOM],
            "may_copy": "yes",
            "modules": modules
            if modules is not None
            else [
                "acme_prod/base,installed,18.0.1.3,0",
                "acme_prod/shop,installed,18.0.1.0,1",
            ],
            **changes,
        }

    def own(self) -> dict[str, Any]:
        return {
            "result": "facts",
            "environment": str(self.env.pk),
            "version": VERSION,
            "fingerprint": "e" * 64,
            "modules": ["base", "web"],
        }

    def run(
        self,
        operation: Operation,
        answers: list[dict[str, Any]] | None = None,
        *,
        check: dict[str, Any] | None = None,
        check_state: str = "succeeded",
        between: Callable[[], None] | None = None,
    ) -> list[dict[str, Any]]:
        """The workflow's activities, with the agent's answers: the check, then each question."""
        said = [check or self.answer()]
        said += answers if answers is not None else [self.facts(), self.own()]
        asked = []
        step = self.jobs.begin_check(str(operation.pk))
        decided: dict[str, Any] = {}
        while step:
            asked.append(step)
            given = {key: step[key] for key in STEP_KEYS}
            task = steps.ensure_task(operation, **given)
            state = check_state if len(asked) == 1 else "succeeded"
            output = said.pop(0)
            report(task, state, output, "execution_error" if state == "failed" else None)
            from workflows import activities

            activities.run_agent_task(str(operation.pk), **given)
            decided = self.jobs.next_step(str(operation.pk))
            step = decided.get("step")
        if between:
            between()
        closed = self.jobs.close_check(str(operation.pk))  # also after a failure, as the workflow
        reason = decided.get("failed") or closed
        from workflows import activities

        activities.finish(str(operation.pk), "failed" if reason else "succeeded", reason)
        operation.refresh_from_db()
        return asked

    def checked(self, user: User | None = None, **how: Any) -> Any:
        response = self.ask(user or self.admin)
        assert response.status_code == 201, response.content
        self.run(self.operation(response.json()["id"]), **how)
        return self.read(response.json()["id"])

    def operation(self, deployment: int) -> Operation:
        from deploy.models import Deployment

        operation = Deployment.objects.get(pk=deployment).operation
        assert operation
        return operation

    def read(self, deployment: int, user: User | None = None) -> dict[str, Any]:
        response = api_as(user or self.admin).get(f"{URL}/{deployment}")
        assert response.status_code == 200, response.content
        said: dict[str, Any] = response.json()
        return said

    def act(self, deployment: int, action: str, user: User | None = None, **body: Any) -> Any:
        url = f"{URL}/{deployment}/actions/{action}"
        return api_as(user or self.admin).post(url, body, format="json")


@pytest.fixture
def world(monkeypatch: Any) -> Deploys:
    return Deploys(monkeypatch)


def rows() -> tuple[int, int]:
    from deploy.models import Deployment

    return Deployment.objects.count(), Operation.objects.count()


def test_a_check_changes_nothing_and_answers_with_the_plan(world: Deploys) -> None:
    found = world.checked()
    assert found["state"] == "ready" and found["failure"] == ""
    plan = found["plan"]
    assert [m["name"] for m in plan["modules"] if m["ticked"]] == ["shop"]
    assert plan["odoo_version"] == VERSION
    assert found["plan_version"] == 1 and found["commit_title"] == "Fix VAT rounding"


def test_the_server_is_asked_first_then_for_its_modules(world: Deploys) -> None:
    operation = world.operation(world.ask(world.admin).json()["id"])
    asked = world.run(operation)
    assert [(s["task_type"], s["args"].get("question")) for s in asked] == [
        ("core.deploy.check", None),
        ("core.deploy.facts", "modules"),
        ("core.deploy.facts", "own_modules"),
    ]
    assert len({s["step_id"] for s in asked}) == 3 and operation.state == "succeeded"


def test_the_modules_come_in_pages_and_a_changed_list_is_asked_again(world: Deploys) -> None:
    first = world.facts(["acme_prod/base,installed,18.0.1.3,0"], next="acme_prod/base")
    changed = world.facts([], fingerprint="1" * 64)
    operation = world.operation(world.ask(world.admin).json()["id"])
    asked = world.run(operation, [first, changed, world.facts(), world.own()])
    assert [s["args"].get("from") for s in asked[1:4]] == [None, "acme_prod/base", None]
    assert operation.state == "succeeded"


def test_a_list_that_never_stands_still_ends_the_check(world: Deploys) -> None:
    pages = [
        world.facts(["acme_prod/base,installed,18.0.1.3,0"], next="a", fingerprint=f"{n}" * 64)
        for n in range(10)
    ]
    found = world.checked(answers=pages)
    assert found["state"] == "failed" and "changed" in found["failure"]


@pytest.mark.parametrize(
    "role,kind,status",
    [
        ("developer", "staging", 201),
        ("developer", "production", 201),  # "request" is enough
        ("operations", "production", 201),
        ("functional_consultant", "staging", 403),
        ("functional_consultant", "production", 403),
    ],
)
def test_the_right_to_check_is_the_right_to_start(
    world: Deploys, role: str, kind: str, status: int
) -> None:
    Environment.objects.filter(pk=world.env.pk).update(kind=kind)
    before = rows()
    assert world.ask(world.person(role)).status_code == status
    assert rows() == ((before[0] + 1, before[1] + 1) if status == 201 else before)


def test_a_person_with_request_may_check_and_do_nothing_else(world: Deploys) -> None:
    from django.core.exceptions import PermissionDenied

    from fleet.operations import services

    Environment.objects.filter(pk=world.env.pk).update(kind="production")
    developer = world.person("developer")
    with pytest.raises(PermissionDenied):
        services.require_capability(
            developer,
            "core.service.restart",
            [{"type": "environment", "id": world.env.pk}],
            {"services": ["odoo18.service"]},
        )


def test_an_action_that_needs_approval_cannot_say_request_is_enough() -> None:
    from django.core.exceptions import ImproperlyConfigured

    from fleet.operations.actions import Action

    with pytest.raises(ImproperlyConfigured):
        Action(
            title="x",
            version=1,
            validate=dict,
            plan=lambda *_: [],
            requires_approval=True,
            request_is_enough=True,
        )


def test_another_clients_records_are_not_there(world: Deploys) -> None:
    mine = world.person("developer")
    foreign_commit = world.commit_of(world.other.project, "b" * 40)
    before = rows()
    assert world.ask(mine, environment=world.other).status_code == 404
    assert world.ask(mine, commit=foreign_commit).status_code == 404
    assert world.ask(world.admin, commit=foreign_commit).status_code == 404
    assert rows() == before
    deployment = world.checked()["id"]
    stranger = world.person("developer", world.c.b)
    assert api_as(stranger).get(f"{URL}/{deployment}").status_code == 404
    assert world.act(deployment, "check", stranger).status_code == 404
    assert world.act(deployment, "tick", stranger, modules={"shop": False}).status_code == 404


@pytest.mark.parametrize("field", ["modules", "addons_path", "plan", "content_number", "state"])
def test_a_request_brings_no_content_of_its_own(world: Deploys, field: str) -> None:
    before = rows()
    assert world.ask(world.admin, **{field: ["x"]}).status_code == 400
    assert rows() == before


def test_the_general_operations_route_cannot_point_at_another_environment(world: Deploys) -> None:
    deployment = world.checked()["id"]
    body = {
        "action_type": "deploy.deployment.check",
        "action_version": 1,
        "targets": [{"type": "environment", "id": world.other.pk}],
        "arguments": {"deployment": deployment},
    }
    response = api_as(world.admin).post(
        "/api/v1/models/operations.operation/",
        body,
        format="json",
        HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex,
    )
    assert response.status_code == 400


def test_ticks_are_by_name_and_only_of_the_plan(world: Deploys) -> None:
    deployment = world.checked()["id"]
    assert world.act(deployment, "tick", modules={"shop": False}).status_code == 200
    found = world.read(deployment)
    assert [m["ticked"] for m in found["plan"]["modules"]] == [False]
    assert world.act(deployment, "tick", modules={"nothing": True}).status_code == 400
    assert world.act(deployment, "tick", folders={"/etc": False}).status_code == 400


def test_a_tick_that_changes_what_is_shown_makes_a_new_version(world: Deploys) -> None:
    deployment = world.checked()["id"]
    for version, ticks in (
        (1, {}),
        (1, {"all_modules": False}),
        (2, {"folders": {CUSTOM: False}}),
        (2, {"folders": {CUSTOM: False}}),
        (3, {"all_modules": True}),
    ):
        assert world.act(deployment, "tick", **ticks).status_code == 200
        assert world.read(deployment)["plan_version"] == version


def test_a_second_check_makes_a_new_version_only_when_something_differs(
    world: Deploys,
) -> None:
    deployment = world.checked()["id"]
    world.act(deployment, "tick", modules={"shop": False})
    assert world.read(deployment)["plan_version"] == 2  # a deploy runs exactly what was shown
    world.act(deployment, "tick", modules={"shop": False})
    for expected, answers in (
        (2, None),
        (3, [world.facts(["acme_prod/base,installed,18.0.1.3,0"]), world.own()]),
    ):
        assert world.act(deployment, "check").status_code == 200
        world.run(world.operation(deployment), answers)
        assert world.read(deployment)["plan_version"] == expected
    assert world.read(deployment)["plan"]["lost_ticks"] == ["shop"]


def test_of_two_checks_the_one_asked_for_later_counts(world: Deploys) -> None:
    deployment = world.checked()["id"]
    world.act(deployment, "check")
    first = world.operation(deployment)

    def ask_again() -> None:
        world.act(deployment, "check")

    world.run(first, [world.facts([]), world.own()], between=ask_again)
    assert world.read(deployment)["state"] == "checking"
    assert world.read(deployment)["plan_version"] == 1
    world.run(world.operation(deployment))
    assert world.read(deployment)["state"] == "ready"


def test_a_server_that_is_not_set_up_is_said_and_a_later_check_succeeds(
    world: Deploys,
) -> None:
    failed = {"message": NOT_SET_UP}
    found = world.checked(check=failed, check_state="failed", answers=[])
    assert found["state"] == "failed" and "not set up" in found["failure"]
    assert world.act(found["id"], "check").status_code == 200
    world.run(world.operation(found["id"]))
    assert world.read(found["id"])["state"] == "ready"


def test_a_server_that_refuses_says_so_without_others_names(world: Deploys) -> None:
    refused = world.refused("Odoo runs as the same user as odoo19.service.")
    found = world.checked(check=refused, answers=[])
    assert found["state"] == "failed" and "odoo19" not in found["failure"]


@pytest.mark.parametrize("answer", [{"result": "busy"}, {"result": "refused"}])
def test_facts_that_were_not_read_fail_the_check(world: Deploys, answer: dict[str, Any]) -> None:
    said = {"environment": str(world.env.pk), "reason": "nope", **answer}
    if said["result"] == "busy":
        said = {"result": "busy"}
    assert world.checked(answers=[said])["state"] == "failed"


def test_the_mark_of_the_settings_file_is_in_no_answer_or_log(world: Deploys) -> None:
    deployment = world.checked()["id"]
    said = json.dumps(world.read(deployment))
    listed = api_as(world.admin).get(URL).content.decode()
    logs = json.dumps([row.detail for row in AuditEvent.objects.all()])
    assert all(MARK not in text for text in (said, listed, logs))
    from deploy.models import Deployment

    stored = Deployment.objects.get(pk=deployment)
    assert stored.conf_fingerprint == MARK and MARK not in json.dumps(stored.plan)


def test_shared_environments_are_counted_for_who_may_not_see_them(world: Deploys) -> None:
    shared = world.answer(
        shared=["database:acme_main"], shared_text=["The role also reaches acme_main."]
    )
    deployment = world.checked(check=shared)["id"]
    mine = world.read(deployment, world.person("developer"))["plan"]["shared"]
    assert mine == {"named": [], "hidden": 1, "unassigned": False}
    assert world.read(deployment)["plan"]["shared"]["named"] == [world.other.name]


def test_an_odoo_that_serves_another_environment_too_is_refused(world: Deploys) -> None:
    database = Resource.objects.get(kind="database", name="acme_main")
    runtime = Resource.objects.get(kind="runtime", name="odoo18.service")
    mine = Resource.objects.get(kind="database", name="acme_prod")
    edge = runtime.relations_out.filter(kind="serves").first()
    for target in (database, mine):
        runtime.relations_out.get_or_create(
            kind="serves", target=target, defaults={"last_scan": runtime.last_scan}
        )
    assert edge is None or edge.kind == "serves"
    before = rows()
    response = world.ask(world.person("developer"))
    assert response.status_code == 400 and rows() == before
    assert world.other.name not in response.content.decode()


def test_the_scan_and_the_check_must_agree_on_the_version(world: Deploys) -> None:
    world.change(attributes={**Resource.objects.get(name="odoo18.service").attributes,
                             "version": {"value": "19.0"}})  # fmt: skip
    found = world.checked()
    assert found["state"] == "failed" and "Scan" in found["failure"]


def test_who_loses_the_right_before_a_step_gets_no_further(world: Deploys) -> None:
    developer = world.person("developer")
    response = world.ask(developer)
    operation = world.operation(response.json()["id"])
    RoleCapability.objects.filter(role__key="developer", capability="deploy_nonprod").update(
        level="none"
    )
    from django.core.exceptions import PermissionDenied

    step = world.jobs.begin_check(str(operation.pk))
    with pytest.raises(PermissionDenied):
        steps.ensure_task(operation, **{key: step[key] for key in STEP_KEYS})
