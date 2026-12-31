"""A refusal by role is marked, a refusal by state is not, and archived rows leave the list."""

from typing import Any

import pytest

from base.accounts import action_reasons as reasons
from base.accounts.action_serializers import actions
from base.accounts.models import Grant, Role, User
from base.audit.models import AuditEvent
from base.mail_server import services as mail
from base.mail_server.models import MailServer
from base.tenancy.models import Client, Environment, Project
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tests.m02_world import ensure_roles
from base.tests.mfa_helpers import add_totp
from base.view_engine.registry import declarations
from fleet.operations import services
from fleet.tests.agents_helpers import make_host
from monitoring.tests.alerts_helpers import make_incident
from monitoring.tests.channel_helpers import mod, model

pytestmark = pytest.mark.django_db

MODELS = "/api/v1/models/"
CLIENTS, ENVS = f"{MODELS}tenancy.client/", f"{MODELS}tenancy.environment/"
OPERATIONS, HOSTS = f"{MODELS}operations.operation/", f"{MODELS}agents.host/"
CHANNELS = f"{MODELS}monitoring.channel/"
SERVERS = f"{MODELS}mail_server.mailserver/"
# Only the person who asked may revise or cancel: an administrator is refused by role too.
OWN = {reasons.PLAN_PRINCIPAL, reasons.CANCEL_PRINCIPAL}


@pytest.fixture
def world() -> dict[str, Any]:
    ensure_roles()
    admin = make_admin("hb-admin")
    client = Client.objects.create(name="Acme Trading", slug="hb-acme")
    project = Project.objects.create(name="Acme ERP", client=client)
    env = Environment.objects.create(
        project=project, client=client, name="Acme ERP / Staging", kind="staging"
    )
    consultant = User.objects.create(username="hb-consultant")
    add_totp(consultant)
    Grant.objects.create(
        user=consultant, role=Role.objects.get(key="functional_consultant"), client=client
    )
    operation = services.create_operation(
        admin,
        action_type="noop.echo",
        action_version=1,
        targets=[{"type": "environment", "id": env.pk}],
        arguments={"message": "Proof"},
        idempotency_key="hb-operation",
    )[0]
    host = make_host("hb-host", enrolled=True)
    make_incident(environment=env)
    return {
        "admin": api_as(admin),
        "consultant": api_as(consultant),
        "client": client,
        "env": env,
        "operation": operation,
        "host": host,
    }


def refused(api: Any, url: str) -> dict[tuple[Any, str], dict[str, Any]]:
    response = api.get(url)
    if response.status_code != 200:
        return {}
    return {
        (row["id"], verb): state
        for row in response.json()["results"]
        for verb, state in row.get("actions", {}).items()
        if not state["allowed"]
    }


def test_actions_mark_only_a_refusal_by_role():
    made = actions(a=reasons.ADMINISTRATOR, b=reasons.RESOURCE_STATE, c=None)
    assert made["a"] == {"allowed": False, "reason": reasons.ADMINISTRATOR, "hidden": True}
    assert made["b"] == {"allowed": False, "reason": reasons.RESOURCE_STATE}
    assert made["c"] == {"allowed": True}


def test_every_row_marks_what_the_role_refuses_and_nothing_else(world):
    """The oracle: what the administrator may do on the same row, and the consultant may not,
    is the role's refusal."""
    seen = 0
    channel(), server()
    urls = [
        f"{MODELS}{name.lower()}/"
        for name, declared in declarations().items()
        if getattr(declared.view, "api", None) is not None
    ]
    assert {CLIENTS, ENVS, OPERATIONS, HOSTS, CHANNELS, SERVERS} <= set(urls)
    for url in urls:
        admin = refused(world["admin"], url)
        for key, state in refused(world["consultant"], url).items():
            if key not in admin:
                seen += 1
                assert state.get("hidden") is True, (url, key, state)
        for key, state in admin.items():
            assert bool(state.get("hidden")) == (state["reason"] in OWN), (url, key, state)
    assert seen > 3


def test_every_refused_call_keeps_its_status(world):
    """What a person sees changes; what the server allows does not."""
    api = world["consultant"]
    client, env, operation = world["client"].pk, world["env"].pk, world["operation"].pk
    host = world["host"].pk
    for url in (
        f"{CLIENTS}{client}/actions/deactivate",
        f"{OPERATIONS}{operation}/actions/fail",
        f"{OPERATIONS}{operation}/actions/retry",
        f"{OPERATIONS}{operation}/actions/cancel",
        f"{OPERATIONS}{operation}/actions/revise",
        f"{OPERATIONS}{operation}/actions/approve",
        f"{OPERATIONS}{operation}/actions/reject",
        f"{HOSTS}{host}/actions/revoke",
        f"{HOSTS}{host}/actions/scan",
    ):
        response = api.post(url, {}, format="json")
        assert response.status_code == 403, (url, response.status_code, response.content)
    for url in (f"{CLIENTS}{client}", f"{ENVS}{env}"):
        assert api.delete(url).status_code == 403, url
        assert api.patch(url, {"name": "x"}, format="json").status_code == 403, url
    # a refusal by state stays a conflict
    admin = world["admin"]
    for url in (f"{CLIENTS}{client}/actions/reactivate", f"{OPERATIONS}{operation}/actions/retry"):
        assert admin.post(url, {}, format="json").status_code == 409, url


def channel() -> Any:
    found = model("Channel").objects.get(kind="in_app")
    return f"{CHANNELS}{found.pk}", found


def server() -> Any:
    found = MailServer.objects.create(name="Out", host="smtp.example.com")
    return f"{SERVERS}{found.pk}", found


@pytest.mark.parametrize("make,listing", [(channel, CHANNELS), (server, SERVERS)])
def test_archive_takes_a_row_out_of_the_list_and_the_filter_finds_it(world, make, listing):
    api = world["admin"]
    url, row = make()

    def listed(query: str = "") -> bool:
        return row.pk in [r["id"] for r in api.get(listing + query).json()["results"]]

    denied = AuditEvent.objects.filter(outcome=AuditEvent.Outcome.DENIED)
    before = denied.count()
    for verb in ("archive", "unarchive"):
        assert world["consultant"].post(f"{url}/actions/{verb}").status_code == 403
    assert denied.count() == before + 2
    assert api.post(f"{url}/actions/archive").status_code == 200
    assert not listed() and listed("?filter=archived")
    assert api.get(url).status_code == 200  # still reachable by id
    assert api.post(f"{url}/actions/archive").status_code == 409
    assert api.post(f"{url}/actions/unarchive").status_code == 200
    assert listed() and not listed("?filter=archived")
    assert set(api.get(url).json()["actions"]) >= {"archive", "unarchive"}
    assert not {"deactivate", "reactivate"} & set(api.get(url).json()["actions"])


def test_an_archived_channel_sends_nothing(world):
    url, row = channel()
    assert world["admin"].post(f"{url}/actions/archive").status_code == 200
    before = model("Delivery").objects.filter(channel=row).count()
    env = world["env"]
    other = Environment.objects.create(
        project=env.project, client=env.client, name="Acme ERP / Test", kind="staging"
    )
    mod("dispatch").dispatch(make_incident(environment=other), "opened")
    assert model("Delivery").objects.filter(channel=row).count() == before


def test_a_recipient_says_that_its_channel_is_archived(world):
    url, row = channel()
    made = world["admin"].post(
        f"{MODELS}monitoring.alertrecipient/", {"channel": row.pk}, format="json"
    )
    assert made.status_code == 201, made.content
    assert made.json()["channel_name"] == row.name
    assert world["admin"].post(f"{url}/actions/archive").status_code == 200
    read = world["admin"].get(f"{MODELS}monitoring.alertrecipient/{made.json()['id']}").json()
    assert read["channel_name"] == f"{row.name} (archived)"


def test_an_archived_mail_server_is_not_used(world):
    url, row = server()
    assert mail.first_active() == row
    assert world["admin"].post(f"{url}/actions/archive").status_code == 200
    assert mail.first_active() is None


def nodes(node: Any) -> Any:
    if isinstance(node, dict):
        yield node
        node = list(node.values())
    if isinstance(node, list):
        for value in node:
            yield from nodes(value)


@pytest.mark.parametrize("name", ["monitoring.Channel", "mail_server.MailServer"])
def test_the_views_have_one_archived_filter_and_no_active_checkbox(world, name):
    response = world["admin"].get(f"/api/v1/views/{name}")
    assert response.status_code == 200, response.content
    found = list(nodes(response.json()))
    drawn = [n for n in found if n.get("type") in ("field", "column")]
    assert not [n for n in drawn if n.get("field") == "active"]
    # a custom filter may ask for any field, by its word
    labels = [n.get("label") for n in found if "operators" not in n]
    assert "Archived" in labels and "Inactive" not in labels and "Active" not in labels
