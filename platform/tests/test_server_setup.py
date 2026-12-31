"""Setting up a server from SHISO: a look, what a person reads, and the order signed for it.
The server's words reach only who may manage servers, and no agent is taken on trust."""

import base64
import json
import uuid
from typing import Any

import pytest
from allauth.core import context
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import RequestFactory

from base.accounts.models import Grant, PersonCapability, Role, User
from base.accounts.services import create_service_account
from base.audit.models import AuditEvent
from base.tests.invitations_grants_helpers import api_as, make_user
from base.tests.mfa_helpers import add_totp, clock, code_at
from discovery.models import Resource
from fleet.agents import job_secrets, steps
from fleet.agents.models import AgentTask
from fleet.operations import approvals, services
from fleet.operations.models import Operation, ResourceLease
from mail.models import Message
from server_config import services as server_config
from server_config import setup
from tests.deploy_check_helpers import STEP_KEYS, World, report
from workflows import activities

pytestmark = pytest.mark.django_db
NEIGHBOUR = "clientb_accounting"
LINES = ["SHISO may back up this Odoo:", "", f"  reaches   database {NEIGHBOUR}, role beta"]


@pytest.fixture
def world(monkeypatch: Any) -> World:
    server_config.replace_key()
    made = World(monkeypatch)
    type(made.c.host).objects.filter(pk=made.c.host.pk).update(machine_id="a" * 32)
    return made


def database(world: World) -> int:
    return Resource.objects.get(kind="database", name="acme_prod").pk


def create(
    world: World, action: str, arguments: dict[str, Any], user: User | None = None
) -> Operation:
    operation, _ = services.create_operation(
        user or world.admin, action_type=action, action_version=1, arguments=arguments,
        idempotency_key=uuid.uuid4().hex, targets=[{"type": "host", "id": world.c.host.pk}],
    )  # fmt: skip
    return operation


def look(world: World, user: User | None = None, **changes: Any) -> Operation:
    arguments = {
        "environment": world.env.pk, "part": "backup", "action": "allow",
        "control": False, "logs": False, "database": database(world), **changes,
    }  # fmt: skip
    return create(world, setup.LOOK, arguments, user)


def start(operation: Operation) -> tuple[dict[str, Any], AgentTask]:
    approval = approvals.current_valid_approval(operation)
    assert not activities.begin_execution(str(operation.pk), approval.pk if approval else 0, 0)
    step = activities.run_action(str(operation.pk))
    assert step is not None
    given = {key: step[key] for key in STEP_KEYS}
    operation.refresh_from_db()
    return given, steps.ensure_task(operation, **given)


def end(operation: Operation, given: dict[str, Any], task: AgentTask, output: Any) -> Operation:
    state = "failed" if output is None else "succeeded"
    error = "execution_error" if output is None else None
    report(task, state, output or {"message": f"no {NEIGHBOUR}"}, error)
    verdict = activities.run_agent_task(str(operation.pk), **given)
    if verdict["outcome"] != "needs_attention":
        activities.finish(str(operation.pk), verdict["outcome"], verdict["reason"])
    operation.refresh_from_db()
    return operation


def looked(world: World, output: Any = None, **changes: Any) -> Operation:
    operation = look(world, **changes)
    return end(operation, *start(operation), output or {"result": "ready", "text": LINES})


def approve(world: World, operation: Operation, user: User | None = None) -> None:
    user = user or world.admin
    with clock(), context.request_context(RequestFactory().post("/")):
        approvals.approve_operation(user, operation, 1, code_at(add_totp_once(user)))


def add_totp_once(user: User) -> str:
    from allauth.mfa.models import Authenticator

    Authenticator.objects.filter(user=user).delete()
    return add_totp(user)


def applied(world: World, output: Any) -> Operation:
    operation = create(world, setup.APPLY, {"look": str(looked(world).pk)})
    approve(world, operation)
    return end(operation, *start(operation), output)


def read(operation: Operation, user: User) -> Any:
    return api_as(user).get(f"/api/v1/server-setup/{operation.pk}/text")


def everything_others_read(operation: Operation) -> str:
    """Every place an operation leaves words in, but the agent's own stored answer."""
    operation.refresh_from_db()
    return json.dumps(
        [
            operation.result,
            [r.content for r in operation.plan_revisions.all()],
            list(AuditEvent.objects.values_list("detail", flat=True)),
            list(Message.objects.values_list("body", flat=True)),
        ],
        default=str,
    )


def developer(world: World, **levels: str) -> User:
    user = make_user("dev")
    Grant.objects.create(user=user, role=Role.objects.get(key="developer"), client=world.c.a)
    for capability, level in levels.items():
        PersonCapability.objects.create(user=user, capability=capability, level=level)
    add_totp(user)
    return user


# --- who reads the server's words ----------------------------------------------------------------


@pytest.mark.parametrize(
    "answer",
    [{"result": "ready", "text": LINES}, {"result": "refused", "reason": f"role of {NEIGHBOUR}"}],
)
def test_the_words_of_a_look_leave_by_one_address_only(world: World, answer: Any) -> None:
    operation = looked(world, answer)
    assert operation.state == Operation.State.SUCCEEDED
    assert NEIGHBOUR not in everything_others_read(operation)
    other = developer(world)
    assert read(operation, other).status_code == 404
    assert (
        NEIGHBOUR not in api_as(other).get("/api/v1/models/operations.operation").content.decode()
    )
    mine = api_as(world.admin).get(f"/api/v1/models/operations.operation/{operation.pk}")
    assert NEIGHBOUR not in mine.content.decode()
    said = read(operation, world.admin)
    assert said.status_code == 200 and NEIGHBOUR in said.content.decode()


@pytest.mark.parametrize("result", ["refused", "failed"])
def test_the_reason_of_a_setup_is_never_kept(world: World, result: str) -> None:
    operation = applied(world, {"result": result, "reason": f"database {NEIGHBOUR} is open"})
    assert operation.state == Operation.State.FAILED
    assert NEIGHBOUR not in everything_others_read(operation)
    assert NEIGHBOUR in read(operation, world.admin).content.decode()
    assert read(operation, developer(world)).status_code == 404


def test_a_task_that_fails_leaves_no_word_of_the_agents(world: World) -> None:
    operation = look(world)
    operation = end(operation, *start(operation), None)
    assert operation.state == Operation.State.FAILED
    assert NEIGHBOUR not in everything_others_read(operation)


@pytest.mark.parametrize(
    "answer",
    [
        {"result": "ready", "text": ["a\x1b[2J"]},
        {"result": "ready", "text": ["safe ‮ evil"]},
        {"result": "ready", "text": ["two\nlines"]},
        {"result": "ready", "text": ["x" * 8193]},
        {"result": "ready", "text": [""] * 1025},
        {"result": "ready", "text": ["x" * 8000] * 8},
        {"result": "ready", "text": [f"a key of SHISO's own: {settings.SECRET_KEY}"]},
        {"result": "ready", "text": "one string"},
        {"result": "ready", "text": [1]},
        {"result": "ready", "text": LINES, "seen": "0" * 64},
        {"result": "done"},
        {"result": "refused", "reason": "a\x07b"},
    ],
)
def test_an_answer_that_cannot_be_shown_gives_no_way_on(world: World, answer: Any) -> None:
    operation = look(world)
    given, task = start(operation)
    report(task, "succeeded", answer, None, valid=False)
    activities.run_agent_task(str(operation.pk), **given)
    activities.finish(str(operation.pk), "succeeded", "")
    said = read(operation, world.admin).json()
    assert said["lines"] == [] and said["reason"] == "" and said["message"] == setup.UNSHOWN
    with pytest.raises(ValidationError):
        create(world, setup.APPLY, {"look": str(operation.pk)})


# --- the right -----------------------------------------------------------------------------------


def test_looking_hangs_on_a_permission_not_on_a_role(world: World) -> None:
    other = developer(world, discover_hosts="all")
    with pytest.raises(PermissionDenied):
        look(world, other)
    PersonCapability.objects.create(user=other, capability="manage_servers", level="all")
    operation = looked_by = look(world, other)
    assert looked_by.state == Operation.State.QUEUED  # nothing to approve: it changes nothing
    end(operation, *start(operation), {"result": "ready", "text": LINES})
    assert read(operation, other).status_code == 200


def test_a_service_account_never_looks(world: World) -> None:
    account = create_service_account(world.admin, world.admin, "bot")
    with pytest.raises((PermissionDenied, ValidationError)):
        look(world, account)


def test_a_development_environment_asks_for_the_code_too(world: World) -> None:
    type(world.env).objects.filter(pk=world.env.pk).update(kind="development")
    operation = create(world, setup.APPLY, {"look": str(looked(world).pk)})
    assert operation.state == Operation.State.WAITING_FOR_APPROVAL
    assert approvals.needs_code(operation)
    add_totp_once(world.admin)
    with pytest.raises(ValidationError):
        approvals.approve_operation(world.admin, operation, 1)


# --- what is signed ------------------------------------------------------------------------------


def order_of(task: AgentTask) -> tuple[dict[str, str], dict[str, Any]]:
    values = job_secrets.give(task.agent, str(task.pk))
    names = sorted((n for n in values if n != "signature"), key=lambda n: int(n.split("_")[1]))
    text = "".join(values[n] for n in names)
    key = Ed25519PublicKey.from_public_bytes(base64.b64decode(server_config.public_key()))
    key.verify(base64.b64decode(values["signature"]), server_config.PREFIX + text.encode())
    return values, json.loads(text)


def running_apply(world: World) -> tuple[Operation, AgentTask]:
    operation = create(world, setup.APPLY, {"look": str(looked(world).pk)})
    approve(world, operation)
    _, task = start(operation)
    AgentTask.objects.filter(pk=task.pk).update(last_offered_at=task.issued_at)
    return operation, task


def test_the_order_carries_the_number_of_the_text_that_shiso_computes(world: World) -> None:
    operation, task = running_apply(world)
    _, order = order_of(task)
    assert order["setup"]["seen"] == setup.text_sum(LINES)
    assert order["setup"]["backup"] == {
        "database": "acme_prod", "database_number": database(world),
    }  # fmt: skip
    assert order["service"] == "systemd:odoo18.service"
    assert order["authority"] == "person_with_code"
    assert order["operation_id"] == str(operation.pk)
    assert NEIGHBOUR not in json.dumps(task.args)


def test_an_order_longer_than_one_value_is_cut_into_several(world: World, monkeypatch: Any) -> None:
    keys = sorted(f"git{n:02}.example.com ssh-rsa {'A' * 700}" for n in range(30))
    member = {
        "also": [], "repository": "git@git.example.com:acme/odoo.git", "submodules": [],
        "host_keys": keys, "accepts_rules": False,
    }  # fmt: skip
    part = setup.Part(frozenset(), lambda environment, runtime, arguments: (member, []))
    monkeypatch.setitem(setup.PARTS, "deploy", part)
    operation = look(world, part="deploy", database=None)
    operation = end(operation, *start(operation), {"result": "ready", "text": LINES})
    apply = create(world, setup.APPLY, {"look": str(operation.pk)})
    approve(world, apply)
    _, task = start(apply)
    AgentTask.objects.filter(pk=task.pk).update(last_offered_at=task.issued_at)
    values, order = order_of(task)
    assert len(values) > 2 and order["setup"]["deploy"]["host_keys"] == keys


def test_no_order_without_a_live_approval(world: World) -> None:
    operation, task = running_apply(world)
    operation.approvals.update(invalidated_at=task.issued_at, invalidation_reason="x")
    with pytest.raises(Exception, match="No secrets"):
        job_secrets.give(task.agent, str(task.pk))


def test_no_order_when_the_environment_changed_since_it_was_approved(world: World) -> None:
    _, task = running_apply(world)
    type(world.env).objects.filter(pk=world.env.pk).update(kind="production")
    with pytest.raises(Exception, match="No secrets"):
        job_secrets.give(task.agent, str(task.pk))


def test_a_new_check_ends_what_the_earlier_one_showed(world: World) -> None:
    first = looked(world)
    apply = create(world, setup.APPLY, {"look": str(first.pk)})
    approve(world, apply)
    looked(world, {"result": "ready", "text": ["changed"]})
    with pytest.raises(ValidationError):
        create(world, setup.APPLY, {"look": str(first.pk)})
    with pytest.raises(Exception):  # noqa: B017  (the workflow's own error)
        start(apply)


def test_after_the_text_is_gone_nothing_can_be_signed(world: World) -> None:
    operation = looked(world)
    task = AgentTask.objects.get(operation=operation)
    task.results.filter(state="succeeded").update(output=None)
    with pytest.raises(ValidationError):
        create(world, setup.APPLY, {"look": str(operation.pk)})
    assert read(operation, world.admin).json()["message"] == setup.GONE


# --- how it ends ---------------------------------------------------------------------------------


def test_done_is_told_on_the_environment(world: World) -> None:
    operation = applied(world, {"result": "done"})
    assert operation.state == Operation.State.SUCCEEDED
    event = AuditEvent.objects.get(action="server_config.environment_set_up")
    assert event.client_id == world.env.client_id
    assert event.detail["databases"] == "acme_prod" and event.detail["part"] == "backup"
    note = Message.objects.get(model="tenancy.environment", body__startswith="Set up")
    assert "acme_prod" in note.body and str(world.env.pk) == note.record_id


@pytest.mark.parametrize("result", ["changed", "busy", "refused", "failed"])
def test_a_known_end_holds_nothing(world: World, result: str) -> None:
    said = {"result": result} | ({"reason": "no"} if result in ("refused", "failed") else {})
    operation = applied(world, said)
    assert operation.state == Operation.State.FAILED
    assert not ResourceLease.objects.filter(released_at=None).exists()
    assert not AuditEvent.objects.filter(action__startswith="server_config.environment").exists()


def test_the_number_of_a_text_is_the_agents(world: World) -> None:
    from pathlib import Path

    path = Path(__file__).parents[2] / "docs/protocol/vectors/setup-sum.json"
    for case in json.loads(path.read_text("utf-8"))["cases"]:
        assert setup.text_sum(case["lines"]) == case["sha256"], case["id"]
