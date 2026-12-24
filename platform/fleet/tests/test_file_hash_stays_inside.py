"""The mark of a whole `odoo.conf` (`odoo_conf_fingerprint`) stays inside SHISO: an operation keeps
it in its plan and its result, and no answer, export, audit row or log gives it, nor a digest of a
plan that holds it."""

import logging
import uuid
from typing import Any

import pytest

from base.audit.models import AuditEvent
from base.tenancy.models import Client, Environment, Project
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.view_engine.registry import declarations
from fleet.operations import actions, services
from fleet.operations.actions import Action
from fleet.operations.models import Operation

pytestmark = pytest.mark.django_db

KEY = "test.file_change"
MARK = "5" * 20 + "c0ffee" * 7 + "ab"  # 64 hex digits, as the server sends it
OPERATIONS = "/api/v1/models/operations.operation/"


def effect(**more: Any) -> dict[str, Any]:
    return {
        "effect": "server_change", "what": "addons_path", "file": "/etc/odoo/odoo.conf",
        "before": ["/srv/old"], "after": ["/srv/new"], "shared": [], "unassigned": False, **more,
    }  # fmt: skip


@pytest.fixture
def take(monkeypatch):
    """An operation whose plan is the effects given, and the administrator who asked for it."""
    declarations()  # loaded once a process: before a made-up action, or it stays in the views
    admin = make_admin("boss")
    client = Client.objects.create(name="Acme", slug="acme")
    project = Project.objects.create(client=client, name="ERP")
    env = Environment.objects.create(project=project, client=client, name="test", kind="staging")

    def run(*effects: dict[str, Any], result: Any = None) -> Operation:
        action = Action(
            title="File change", version=1, validate=lambda a: a,
            plan=lambda targets, arguments, viewer: list(effects), requires_approval=True,
            target_types=frozenset({"environment"}),
        )  # fmt: skip
        monkeypatch.setitem(actions.ACTIONS, KEY, action)
        operation, _ = services.create_operation(
            admin, action_type=KEY, action_version=1, arguments={},
            idempotency_key=uuid.uuid4().hex,
            targets=[{"type": "environment", "id": env.pk}],
        )  # fmt: skip
        if result is not None:
            Operation.objects.filter(pk=operation.pk).update(result=result)
        return operation

    run.admin = admin  # type: ignore[attr-defined]
    return run


def digest_of(operation: Operation) -> str:
    return services.latest_revision(operation).digest


def read(user: Any, path: str) -> str:
    response: Any = api_as(user).get(path)
    assert response.status_code == 200, (path, response.status_code)
    if response.streaming:
        return str(b"".join(response.streaming_content).decode())
    return str(response.content.decode())


def answers(user: Any, operation: Operation) -> dict[str, str]:
    paths = (f"{OPERATIONS}{operation.pk}", OPERATIONS, "/api/v1/exports/operations.Operation")
    return {path: read(user, path) for path in paths}


def test_the_plan_gives_neither_the_mark_nor_a_digest_of_it(take):
    operation = take(effect(odoo_conf_fingerprint=MARK))
    assert MARK in str(services.latest_revision(operation).content)  # SHISO keeps it
    digest = digest_of(operation)
    for path, text in answers(take.admin, operation).items():
        assert MARK not in text, path
        assert digest not in text, path
    seen = api_as(take.admin).get(f"{OPERATIONS}{operation.pk}").json()
    assert seen["latest_plan"]["content"]["effects"][0]["after"] == ["/srv/new"]  # the rest stays
    assert seen["latest_plan"]["number"] == 1


def test_a_plan_without_a_mark_still_shows_its_digest(take):
    """Holds already."""
    operation = take(effect())
    seen = api_as(take.admin).get(f"{OPERATIONS}{operation.pk}").json()
    assert seen["latest_plan"]["digest"] == digest_of(operation)
    assert seen["plan_identifiers"]["digest"] == digest_of(operation)


@pytest.mark.parametrize("several", [False, True], ids=["one-step", "several-steps"])
def test_the_result_does_not_give_the_mark(take, several):
    entry = {
        "task_id": str(uuid.uuid4()), "type": "core.deploy.check",
        "output": {"result": "checked", "odoo_conf_fingerprint": MARK},
    }  # fmt: skip
    result = {"steps": {"step-1": entry, "step-2": entry}} if several else entry
    operation = take(effect(), result=result)
    for path, text in answers(take.admin, operation).items():
        assert MARK not in text, path
    seen = api_as(take.admin).get(f"{OPERATIONS}{operation.pk}").json()
    assert "checked" in str(seen["result"])  # only the mark is left out


def test_no_audit_row_and_no_log_holds_the_mark(take, caplog):
    """Holds already."""
    caplog.set_level(logging.DEBUG)
    operation = take(effect(odoo_conf_fingerprint=MARK))
    answers(take.admin, operation)
    rows = str(list(AuditEvent.objects.values()))
    assert MARK not in rows and digest_of(operation) not in rows
    assert MARK not in caplog.text
