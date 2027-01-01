"""Every write through the model API leaves exactly one audit row, written by the engine
(decision 0176 Q3, audit packet R3: BASE-02, D10). Event names are
`<model>.created|updated|deleted`; the row names its target by model and id; detail holds
field names, never values."""

import ast
import json
from pathlib import Path

import pytest
from django.conf import settings
from rest_framework.test import APIClient

from base.accounts.models import User
from base.audit.models import AuditEvent, AuditEventType
from base.tenancy.models import Client, Environment, Project
from base.tests.invitations_grants_helpers import make_admin

pytestmark = pytest.mark.django_db


def api_as(user: User) -> APIClient:
    client = APIClient()
    client.default_format = "json"
    client.force_authenticate(user)
    return client


BASE = "/api/v1/models/tenancy"
PLANTED = "Zx9-not-for-the-audit-trail"


@pytest.fixture
def api():
    return api_as(make_admin("audit-boss"))


@pytest.fixture
def tree() -> dict[str, object]:
    client = Client.objects.create(name="Acme", slug="acme")
    project = Project.objects.create(client=client, name="ERP")
    env = Environment.objects.create(project=project, client=client, name="prod", kind="production")
    return {"client": client, "project": project, "environment": env}


def new_rows(before: int, target_type: str) -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(pk__gt=before, target_type=target_type))


def last_id() -> int:
    last = AuditEvent.objects.order_by("-pk").first()
    return last.pk if last else 0


def assert_one_declared_row(before: int, label: str, action: str, target_id: object) -> AuditEvent:
    (row,) = new_rows(before, label)
    assert (row.action, row.target_id, row.outcome) == (action, str(target_id), "success")
    assert AuditEventType.objects.filter(action=action).exists(), f"{action} is not declared"
    assert row.client_id is None  # decision 0176 Q3 (a): no protecting link
    return row


def test_creating_a_client_writes_one_row_and_no_values(api):
    before = last_id()
    response = api.post(f"{BASE}.client/", {"name": "Zed", "slug": "zed", "tax_id": PLANTED})
    assert response.status_code == 201, response.content
    row = assert_one_declared_row(before, "tenancy.client", "client.created", response.json()["id"])
    assert PLANTED not in json.dumps(row.detail)


def test_creating_a_project_writes_one_row(api, tree):
    before = last_id()
    response = api.post(f"{BASE}.project/", {"client": tree["client"].pk, "name": "New"})
    assert response.status_code == 201, response.content
    assert_one_declared_row(before, "tenancy.project", "project.created", response.json()["id"])


def test_creating_an_environment_writes_one_row(api, tree):
    before = last_id()
    response = api.post(
        f"{BASE}.environment/",
        {"project": tree["project"].pk, "name": "stage", "kind": "staging"},
    )
    assert response.status_code == 201, response.content
    assert_one_declared_row(
        before, "tenancy.environment", "environment.created", response.json()["id"]
    )


@pytest.mark.parametrize("model", ["client", "project", "environment"])
def test_updating_writes_one_row_that_names_the_field_not_its_value(api, tree, model):
    obj = tree[model]
    before = last_id()
    response = api.patch(f"{BASE}.{model}/{obj.pk}", {"name": PLANTED}, format="json")
    assert response.status_code == 200, response.content
    row = assert_one_declared_row(before, f"tenancy.{model}", f"{model}.updated", obj.pk)
    assert "name" in json.dumps(row.detail) and PLANTED not in json.dumps(row.detail)


@pytest.mark.parametrize("model", ["environment", "project", "client"])
def test_deleting_writes_one_row_that_outlives_the_record(api, tree, model):
    if model != "environment":  # delete the children first: history blocks a delete (Q3 c)
        Environment.objects.all().delete()
    if model == "client":
        Project.objects.all().delete()
    obj = tree[model]
    pk = obj.pk
    before = last_id()
    response = api.delete(f"{BASE}.{model}/{pk}")
    assert response.status_code == 204, response.content
    assert_one_declared_row(before, f"tenancy.{model}", f"{model}.deleted", pk)


def test_a_refused_or_failed_write_writes_no_success_row(api, tree):
    before = last_id()
    assert api.delete(f"{BASE}.client/{tree['client'].pk}").status_code == 409  # has projects
    assert api.post(f"{BASE}.project/", {"name": ""}).status_code == 400
    assert [r for r in new_rows(before, "tenancy.client") if r.outcome == "success"] == []
    assert new_rows(before, "tenancy.project") == []


def test_the_engine_audits_every_model_that_offers_a_write_or_it_is_listed_here():
    """A new writable model must either get engine audit rows or be named here with the service
    that audits it by hand (and the test of that audit)."""
    from base.view_engine.registry import VIEWSETS

    serviced = {  # model -> its own audited service
        "accounts.User", "accounts.Grant", "accounts.Invitation", "accounts.SavedFilter",
        "accounts.Role", "accounts.ServiceAccount", "accounts.ApiToken",
        "configuration.Setting", "agents.Host", "modules.Module", "discovery.Resource",
        "discovery.DriftProposal", "operations.Operation", "monitoring.Incident",
        "monitoring.AlertRule", "monitoring.AlertMute", "monitoring.MaintenanceWindow",
        "monitoring.Channel", "monitoring.AlertRecipient",
        "vault.Secret",
        "deploy.Deployment",  # deploy/tests: a check is an operation, a tick writes its own row
    }  # fmt: skip
    personal = {"mail.Notification"}  # one's own "read" mark: nothing others could ask about
    engine = {"tenancy.Client", "tenancy.Project", "tenancy.Environment", "mail_server.MailServer"}
    engine |= {"source.Repository", "source.EnvironmentBranch", "backup_storage.Destination"}
    writable = {
        model
        for model, view in VIEWSETS.items()
        if not view.api.read_only and not view.api.list_only or view.api.actions
    }
    assert writable - serviced - engine - personal == set()
    for label in engine:
        name = label.split(".")[1].lower()
        for verb in ("created", "updated", "deleted"):
            assert AuditEventType.objects.filter(action=f"{name}.{verb}").exists()


def test_each_event_type_declares_the_keys_its_rows_carry():
    types = {t.action: set(t.detail_keys) for t in AuditEventType.objects.all()}
    for model in ("project", "environment"):
        for verb in ("created", "updated", "deleted"):
            assert types[f"{model}.{verb}"] <= {"fields"}
    assert types["client.deleted"] <= {"fields", "lines"}


def _record_calls(root: Path):
    for path in root.rglob("*.py"):
        if "tests" in path.parts or "migrations" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "record"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "audit"
                and len(node.args) >= 2
                and isinstance(node.args[1], ast.Constant)
            ):
                yield path, node


def test_every_action_written_in_code_is_declared_and_its_literal_detail_keys_too():
    types = {t.action: set(t.detail_keys) for t in AuditEventType.objects.all()}
    problems = []
    for path, call in _record_calls(Path(settings.BASE_DIR)):
        action = call.args[1].value
        if action not in types:
            problems.append(f"{path.name}: {action} is not declared")
            continue
        for kw in call.keywords:
            if kw.arg == "detail" and isinstance(kw.value, ast.Dict):
                keys = {str(k.value) for k in kw.value.keys if isinstance(k, ast.Constant)}
                if keys - types[action]:
                    extra = sorted(str(k) for k in keys - types[action])
                    problems.append(f"{path.name}: {action} writes {extra}")
    assert problems == []


def test_no_declared_detail_key_can_hold_a_secret():
    suspicious = ("password", "secret", "passwd", "private_key", "api_key", "authorization")
    offenders = [
        (t.action, k)
        for t in AuditEventType.objects.all()
        for k in t.detail_keys
        if any(s in k for s in suspicious)
    ]
    assert offenders == []


def test_an_issued_token_and_a_new_service_account_leave_no_secret_in_any_row(api):
    from base.accounts import services
    from base.accounts.models import User

    admin = User.objects.get(username="audit-boss")
    owner = User.objects.get(pk=admin.pk)
    response = api.post(
        "/api/v1/models/accounts.serviceaccount/", {"username": "svc-audit", "owner": owner.pk}
    )
    assert response.status_code in (201, 400), response.content
    sa = User.objects.filter(username="svc-audit").first()
    raw = ""
    if sa is not None:
        _, raw = services.issue_api_token(admin, sa)
    blob = json.dumps(list(AuditEvent.objects.values_list("detail", flat=True)))
    assert not raw or raw not in blob
    assert "shiso_" not in blob.replace("shiso_system", "")
