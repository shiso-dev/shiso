"""Operations, end to end (`pytest -m operations_gate`; runs in the CI test job).

End to end through the public API with real worker and dispatcher subprocesses. The world
(`m02_world.py`) is two clients with a project and two environments each, an MFA-enrolled
administrator and a second approver, a developer per client, a project-scoped user on A, and a
service account (owned by each developer) with an API token. Assertions use the API, the audit
table, Temporal's own history and the process outcomes. Exceptions, each said where it happens:
`revise_plan` has no endpoint yet (a service call) and the lease check is service-level (no
execution boundary before M04). Results are read through the operation detail API (U3c).
"""

import os
import signal
import subprocess
import sys
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest
from allauth.usersessions.models import UserSession
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.utils import timezone
from rest_framework.test import APIClient

from backup.models import Backup
from base.accounts.authority import AuthorityContext
from base.accounts.models import (
    InterfacePreference,
    NavigationEntry,
    PersonCapability,
    Role,
    RoleCapability,
    SavedFilter,
    TrustedBrowser,
)
from base.audit.models import AuditEvent, ServerError
from base.backup_storage.models import Destination
from base.configuration.models import Setting
from base.modules.models import Module as ModuleRow
from base.tenancy.models import Environment
from base.tests.environment import PLATFORM_DIR
from base.tests.m02_sweep import SEGMENT_KIND, Route, discover
from base.tests.m02_world import Resp, World, bearer_client, ok
from base.tests.model_urls import model_url, token_url, tokens_of
from base.tests.outbox_helpers import committed as committed
from base.tests.outbox_helpers import dispatch_once as dispatch_once
from base.tests.outbox_helpers import dispatcher_env as dispatcher_env
from base.tests.outbox_helpers import run_async as run_async
from base.tests.outbox_helpers import run_ids as run_ids
from base.tests.outbox_helpers import temporal as temporal
from base.tests.workflow_helpers import FULL_RUN as FULL_RUN
from base.tests.workflow_helpers import activities_run as activities_run
from base.tests.workflow_helpers import outcome as outcome
from base.tests.workflow_helpers import rejections as rejections
from base.tests.workflow_helpers import start_worker as start_worker
from base.tests.workflow_helpers import wait_phase as wait_phase
from base.tests.workflow_helpers import wait_until as wait_until
from base.vault.models import Secret
from deploy.models import Deployment
from discovery.models import Resource
from discovery.tests.m02_world import world as world
from fleet.operations import approvals, leases
from fleet.operations.models import Approval, Operation, OutboxEvent
from fleet.tests.m02_world import reap as reap
from mail.models import Notification
from monitoring.models import AlertRule
from monitoring.tests.alerts_helpers import make_incident
from source.models import Branch, Commit, EnvironmentBranch, Repository

pytestmark = pytest.mark.operations_gate


@pytest.fixture(autouse=True)
def _no_production_code(monkeypatch):
    """These tests are about approval mechanics, not the production code (own tests for that)."""
    monkeypatch.setattr(approvals, "involves_production", lambda operation: False)


integration = pytest.mark.integration
rolled_back = pytest.mark.django_db
REPO_ROOT = PLATFORM_DIR.parent
START = OutboxEvent.Kind.START_WORKFLOW


def approve(api: APIClient, operation_id: str, revision: int = 1) -> Resp:
    return api.post(
        f"/api/v1/models/operations.operation/{operation_id}/actions/approve",
        {"plan_revision": revision},
        format="json",
    )


def detail(w: World, operation_id: str) -> dict[str, Any]:
    body: dict[str, Any] = ok(
        w.admin_api.get(f"/api/v1/models/operations.operation/{operation_id}")
    )
    return body


def workflow_of(operation_id: str) -> str:
    return str(
        OutboxEvent.objects.get(operation_id=operation_id, kind=START).payload["workflow_id"]
    )


def result_of(w: World, operation_id: str) -> Any:
    return detail(w, operation_id)["result"]


def audit_events(action: str, **filters: Any) -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action=action, **filters).order_by("id"))


# --- 1. A01: no cross-client access through any implemented path -----------------------------

METHODS = ("get", "put", "patch", "delete", "post")
# client-owned data; a scan is not (it needs discover_hosts), a resource is (view_inventory)
SCOPED_KINDS = ("client", "project", "environment", "operation", "resource")


def ids_of(w: World, side: Any) -> dict[str, Any]:
    """The objects of one client, by the kinds a route parameter can name."""
    return {
        "client": side.client["id"],
        "project": side.project["id"],
        "environment": side.envs["prod"]["id"],
        "operation": side.operation_id,
        "grant": side.grant_ids[0],
        "user": side.dev.pk,
        "role": Role.objects.get(key="developer").pk,
        "service_account": side.sa["id"],
        "token": side.sa_token_id,
        "capability": "view_logs",
        "host": side.host["id"],
        "scan": side.scan_id,
        "resource": side.resource_id,
        "proposal": side.proposal_id,
        "incident": side.incident_id,
        "backup": side.backup_id,
        "repository": side.repository_id,
        "branch": side.branch_id,
        "commit": side.commit_id,
        "deployment": side.deployment_id,
        "environment_branch": side.environment_branch_id,
        "backup_destination": side.backup_destination_id,
        "saved_filter": side.saved_filter_id,
        "navigation_entry": side.navigation_entry_id,
        "trusted_browser": side.trusted_browser_id,
        "user_session": side.user_session_id,
        "server_error": side.server_error_id,
        "chatter_message": side.chatter_message_id,
        "chatter_file": side.chatter_file_id,
        "notification": side.notification_id,
        "setting": Setting.objects.values_list("pk", flat=True).earliest("pk"),
        "alert_rule": AlertRule.objects.values_list("pk", flat=True).earliest("pk"),
        "maintenance_window": 999_001,  # windows and mutes belong to no client: nothing to leak
        "alert_mute": 999_002,
        "channel": 999_003,  # channels, recipients and deliveries are administrator only
        "alert_recipient": 999_004,
        "delivery": 999_005,
        "mail_server": 999_006,  # administrator only
        "module": ModuleRow.objects.get(name="base").pk,
        "secret": Secret.objects.get_or_create(name="gate.secret")[0].pk,  # administrator only
        "audit_event": AuditEvent.objects.values_list("pk", flat=True).earliest("pk"),
        "settings_section": "backup",  # administrator only
        "module_name": "base",
        "module_file": "icon.svg",
        "trigger_secret": "no-such-secret",
    }


def b_values(w: World) -> dict[str, set[str]]:
    """Every id of client B that a response must never show, by kind (as strings)."""
    b = ids_of(w, w.b)
    out = {kind: {str(value)} for kind, value in b.items()}
    out["environment"] |= {str(env["id"]) for env in w.b.envs.values()}
    out["grant"] |= {str(g) for g in w.b.grant_ids}
    return out


# response fields that hold another object's id, and the kind of that object
FIELD_KINDS = {
    "client": "client", "project": "project", "environment": "environment",
    "resource": "resource", "source": "resource", "target": "resource",
    "start_project": "project", "repository": "repository", "branch": "branch",
}  # fmt: skip


def leaks(w: World, route: Route, response: Resp) -> list[str]:
    """Where a response shows client B: its names or secrets anywhere, its ids structurally."""
    text = (
        b"".join(response.streaming_content).decode("utf-8-sig")
        if response.streaming
        else response.content.decode()
    )
    found = [s for s in (w.marker, w.b.operation_id, w.b.sa_raw) if s in text]
    if not 200 <= response.status_code < 300 or not text:
        return found
    if response.get("Content-Type", "").startswith("text/csv"):
        return found  # CSV renders scoped names, not structural IDs; test_u4c_export checks fields.
    body = response.json()
    if isinstance(body, dict) and "results" in body:
        body = body["results"]
    b = b_values(w)
    for row in body if isinstance(body, list) else [body]:
        if not isinstance(row, dict):
            continue
        kind = SEGMENT_KIND.get(route.collection)
        if kind and str(row.get("id")) in b[kind]:
            found.append(f"row of B: {kind} {row['id']}")
        if route.collection == "navigation-entries" and row.get("kind") in {"project", "host"}:
            if str(row.get("object_id")) in b[row["kind"]]:
                found.append(f"navigation target of B: {row['object_id']}")
        found += [
            f"{field} {row[field]} of B"
            for field, owner in FIELD_KINDS.items()
            if str(row.get(field)) in b[owner]
        ]
        found += [
            f"target {t} of B" for t in row.get("targets", []) if str(t["id"]) in b[t["type"]]
        ]
        found += [  # a resource names its members by id: only the caller's own environments
            f"derived member {field} {m[field]} of B"
            for m in (row.get("derived") or {}).get("members", [])
            for field in ("environment", "project", "client")
            if str(m[field]) in b[field]
        ]
    return found


LOG_READS = ("logs", "context", "export")  # /monitoring/logs/, its context/ and export/


def find_log(w: World, side: Any) -> None:
    """The environment of this client whose Odoo log can be read, and the key of that log, as an
    administrator sees them. With a key that does not exist a refusal would prove nothing."""
    for env in side.envs.values():
        side.log_subject = f"environment:{env['id']}"
        shown = w.admin_api.get(f"/api/v1/monitoring/logs/sources/?subject={side.log_subject}")
        keys = [s["key"] for s in shown.json()["sources"]] if shown.status_code == 200 else []
        if odoo := [key for key in keys if key.startswith(("odoo:", "container:"))]:
            side.log_source = odoo[0]
            return
    raise AssertionError("the world has no Odoo log for this client")


def request_body(w: World, ids: dict[str, Any], collection: str = "") -> dict[str, Any]:
    """One body for every route: it names client B everywhere a request can name an object."""
    body = {
        "name": "swept",
        "slug": "swept",
        "kind": "staging",
        "client": ids["client"],
        "project": ids["project"],
        "environment": ids["environment"],
        "branch": ids["branch"],
        "plan_revision": 1,
        "action_type": "noop.echo",
        "action_version": 1,
        "targets": [{"type": "client", "id": ids["client"]}],
        "arguments": {"message": "swept"},
        "user": w.a.dev.pk,
        "owner": w.a.dev.pk,
        "role": "developer",
        "email": "swept@example.com",
        "username": "swept",
    }
    if collection in ("adoption-preview", "adopt-many"):
        body.update(resources=[ids["resource"]], acknowledge=True)
    if collection in LOG_READS:
        theirs = ids["environment"] == w.b.envs["prod"]["id"]  # else an object that does not exist
        subject = w.b.log_subject if theirs else f"environment:{ids['environment']}"
        body.update(subject=subject, source=w.b.log_source, at=1)
    if collection == "navigation-entries":
        body.update(kind="project", object_id=ids["project"], pinned=True)
    if collection == "interface-preferences":
        body.update(
            start_page="project", start_project=ids["project"], action_views={"/projects": "list"}
        )
    return body


def call(api: APIClient, method: str, url: str, body: dict[str, Any]) -> Resp:
    if method in ("get", "delete"):
        return getattr(api, method)(url)
    return getattr(api, method)(url, body, format="json", HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)


def world_snapshot(w: World) -> dict[str, Any]:
    """Everything an administrator can list, minus the one field a token request changes."""
    out: dict[str, Any] = {
        path: ok(w.admin_api.get(model_url(path)))
        for path in (
            "clients", "projects", "environments", "operations", "grants", "service-accounts",
            "hosts", "scans", "resources", "relations", "proposals",
        )
    }  # fmt: skip
    for side in (w.a, w.b):
        tokens = ok(w.admin_api.get(tokens_of(side.sa["id"])))
        out[f"tokens-{side.sa['id']}"] = [
            {k: v for k, v in t.items() if k != "last_used_at"} for t in tokens
        ]
    return out


@rolled_back
@pytest.mark.smoke
def test_a01_no_cross_client_access_through_any_api_route(world: World, capsys, settings, tmp_path):
    """Every route under /api/, every method, three client-A principals, client B's objects."""
    w = world
    settings.MEDIA_ROOT = str(tmp_path / "filestore")
    for side in (w.a, w.b):
        side.saved_filter_id = SavedFilter.objects.create(
            owner=side.dev,
            name=side.client["name"] + " private filter",
            model="tenancy.Environment",
            presets=[],
        ).pk
        side.incident_id = make_incident(
            environment=Environment.objects.get(pk=side.envs["staging"]["id"])
        ).pk
        side.backup_id = Backup.objects.create(
            environment_id=side.envs["staging"]["id"],
            client_name=side.client["name"],
            step_id="step-1",
        ).pk
        side.repository_id = Repository.objects.create(
            project_id=side.project["id"], address=f"https://git.example/{side.client['name']}.git"
        ).pk
        side.branch_id = Branch.objects.create(repository_id=side.repository_id, name="main").pk
        side.commit_id = Commit.objects.create(
            repository_id=side.repository_id, number="a" * 40, committed_at=timezone.now()
        ).pk
        side.deployment_id = Deployment.objects.create(
            environment_id=side.envs["staging"]["id"],
            commit_id=side.commit_id,
            commit_number="a" * 40,
            commit_title=side.client["name"],
        ).pk
        side.environment_branch_id = EnvironmentBranch.objects.create(
            environment_id=side.envs["staging"]["id"], branch_id=side.branch_id
        ).pk
        side.backup_destination_id = Destination.objects.create(
            name=f"Storage of {side.client['name']}", kind="local", client_id=side.client["id"]
        ).pk
        side.navigation_entry_id = NavigationEntry.objects.create(
            user=side.dev, kind="project", object_id=side.project["id"], pinned=True
        ).pk
        side.trusted_browser_id = TrustedBrowser.objects.create(
            user=side.dev,
            token_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            label="Chrome on Windows",
            expires_at=timezone.now() + timedelta(days=30),
        ).pk
        side.user_session_id = UserSession.objects.create(
            user=side.dev, session_key=uuid.uuid4().hex, ip="127.0.0.1"
        ).pk
        posted = ok(
            side.dev_api.post(
                f"/api/v1/mail/threads/tenancy.project/{side.project['id']}/messages/",
                {
                    "kind": "message",
                    "body": f"{side.client['name']} private message",
                    "files": [SimpleUploadedFile("private.txt", side.client["name"].encode())],
                },
                format="multipart",
            ),
            201,
        )
        side.chatter_message_id = posted["id"]
        side.chatter_file_id = posted["attachments"][0]["id"]
        side.notification_id = Notification.objects.create(
            message_id=posted["id"], person=side.dev, channel="bell"
        ).pk
        side.server_error_id = ServerError.objects.create(
            error_id=uuid.uuid4().hex, user=side.dev, method="GET", path="/api/v1/x", version="1",
            exception_type="builtins.X", message="m", traceback="tb",
        ).pk  # fmt: skip
        InterfacePreference.objects.create(
            user=side.dev,
            start_page="project",
            start_project=side.project["id"],
            action_views={"/projects": "list"},
        )
    for name, side in (
        ("a", w.a),
        ("b", w.b),
    ):  # what a scan stores, so that there is a log to read
        Resource.objects.filter(pk=side.resource_id).update(
            attributes={"unit": f"odoo-{name}.service"}
        )
    find_log(w, w.b)
    for path in ("", "context/", "export/"):  # the same reads by an administrator are found
        read = {"subject": w.b.log_subject, "source": w.b.log_source, "at": 1}
        found = w.admin_api.post(f"/api/v1/monitoring/logs/{path}", read, format="json")
        assert found.status_code != 404, (path, found.content)
    saved_before = list(SavedFilter.objects.order_by("pk").values())
    pins_before = list(NavigationEntry.objects.order_by("pk").values())
    preferences_before = list(InterfacePreference.objects.order_by("pk").values())
    # the three principals may adopt within their own scope (a role an administrator raised), so the
    # accept/edit/reject/unadopt routes are attacked with client B's ids by principals that are
    # allowed to call them, not only refused for lacking the capability
    RoleCapability.objects.filter(role__key="developer", capability="adopt_inventory").update(
        level="assigned"
    )
    # per-person permissions (decision 0135): a raise for developer A and a lowering for the
    # project-scoped user. A raise never reaches client B; a lowering removes it inside the grant.
    for capability in ("approve_prod_change", "overwrite_prod", "initiate_prod_deploy"):
        PersonCapability.objects.create(user=w.a.dev, capability=capability, level="all")
    PersonCapability.objects.create(user=w.proj_user, capability="deploy_nonprod", level="none")
    raised = AuthorityContext.for_user(w.a.dev, "approve_prod_change")
    assert raised.granted_client_ids == {w.a.client["id"]}
    assert not AuthorityContext.for_user(w.proj_user, "deploy_nonprod").environment_ids
    routes, problems = discover()
    assert not problems, "the A01 sweep cannot cover every /api/ route:\n" + "\n".join(problems)
    principals = {
        "developer A": w.a.dev_api,
        "project-scoped user A": w.proj_api,
        "service account A (bearer token)": w.a.sa_api,
    }
    a_ids, b_ids = ids_of(w, w.a), ids_of(w, w.b)
    ghost_ids = {kind: 2_000_000_000 for kind in b_ids} | {"operation": str(uuid.uuid4())}
    # the legacy layout (V1P10) is really there for an administrator: both environments, and a
    # PostgreSQL server that holds both clients' databases
    whole = ok(w.admin_api.get(f"/api/v1/models/discovery.resource/{a_ids['resource']}"))["derived"]
    assert len(whole["members"]) == 2 and whole["isolation"] == "needs_separation"
    legacy = ok(w.admin_api.get(f"/api/v1/models/discovery.resource/{w.a.legacy_server_id}"))[
        "derived"
    ]
    assert len(legacy["members"]) == 2 and legacy["shared"] is True
    before = world_snapshot(w)
    successes_before = (
        AuditEvent.objects.filter(
            actor__in=[w.a.dev.pk, w.proj_user.pk, w.a.sa["id"]], outcome="success"
        )
        .exclude(action__in=["list.exported", "mfa.trust_forgotten"])  # own-account only
        .count()
    )  # Consuming a read export deliberately audits it.
    covered: set[str] = set()
    requests = 0
    bad: list[str] = []

    for who, api in principals.items():
        # Positive control: a 403/404 below means "refused", not "this principal is broken".
        shown = ok(api.get(f"/api/v1/models/discovery.resource/{a_ids['resource']}"))["derived"]
        assert [m["environment"] for m in shown["members"]] == [w.a.envs["staging"]["id"]], who
        assert (shown["shared"], shown["isolation"]) == (True, "needs_separation"), (
            who
        )  # not secret
        for route in routes:
            kind = SEGMENT_KIND.get(route.collection, "")
            if kind in SCOPED_KINDS and route.kinds in ((), (kind,)):  # a list or a detail route
                response = api.get(route.url(a_ids))
                assert response.status_code == 200, (who, route.name, response.status_code)
                if not route.params:
                    listed = {str(r["id"]) for r in response.json()["results"]}
                    assert {str(a_ids[kind])} <= listed, (who, route.name, "own row missing")
        for route in routes:
            covered.add(route.name)
            url = route.url(b_ids)
            if route.collection == "search":
                url += f"?q={w.marker}"
            if route.name == "api-monitoring-series":
                url += f"?subject=environment:{b_ids['environment']}&metric=http.up&range=6h"
            if route.name == "api-monitoring-logs-sources":
                url += f"?subject={w.b.log_subject}"
            if route.name == "api-saved-filters":
                url += "?model=tenancy.Environment"
            for method in METHODS:
                response = call(api, method, url, request_body(w, b_ids, route.collection))
                requests += 1
                allowed = (
                    {400, 403, 404, 405}
                    if method == "post" and not route.params
                    else {403, 404, 405}
                )
                if method == "get" and not route.params:
                    allowed |= {200}
                if route.collection in LOG_READS and method == "post":
                    allowed = {404}  # a readable body: the scope check itself must refuse
                if route.name == "api-monitoring-logs-sources" and method == "get":
                    allowed = {404}  # it has no route parameter, but its subject is client B's
                if route.name == "api-view-preferences":
                    # These act only on the caller's preferences, never the forged B owner/id.
                    if method == "patch":
                        allowed |= {400}  # The attack body has no valid columns.
                    if method == "delete":
                        allowed |= {200}  # Resetting one's own defaults is permitted.
                if route.name == "api-session-activity" and method == "post":
                    allowed |= {204}  # It only touches the caller's own session clock.
                if route.name == "api-forget-trusted-browsers" and method == "post":
                    allowed |= {204}  # It only ends the caller's own trusted browsers (0138).
                if route.name == "api-interface-preferences" and method == "patch":
                    allowed |= {400}  # A foreign project is not one of the caller's pins.
                if route.name == "api-mail-preferences" and method == "patch":
                    allowed |= {400}  # Only the caller's own choice; the attack body has none.
                where = f"{who}: {method.upper()} {url} -> {response.status_code}"
                if response.status_code not in allowed:
                    bad.append(f"{where} (allowed {sorted(allowed)})")
                bad += [f"{where} leaks {x}" for x in leaks(w, route, response)]
                if response.status_code == 400:
                    # "Unknown target" must look exactly like a target that does not exist.
                    ghost = call(
                        api,
                        method,
                        route.url(ghost_ids),
                        request_body(w, ghost_ids, route.collection),
                    )
                    if (ghost.status_code, ghost.content) != (400, response.content):
                        bad.append(f"{where}: differs from a request for a missing object")
            if not route.params:  # list filters may narrow a scoped list, never widen it
                for query in ("client", "project", "environment"):
                    separator = "&" if "?" in url else "?"
                    response = api.get(f"{url}{separator}{query}={b_ids[query]}")
                    requests += 1
                    if response.status_code not in (200, 400, 403, 404, 405):
                        bad.append(f"{who}: GET {url}?{query}=B -> {response.status_code}")
                    bad += [
                        f"{who}: GET {url}?{query}=B leaks {x}" for x in leaks(w, route, response)
                    ]
    assert bad == [], "client B is reachable:\n" + "\n".join(bad)

    # explicit empty answers for the filters the API supports
    for api in principals.values():
        assert (
            api.get(f"/api/v1/models/tenancy.project/?client={w.b.client['id']}").json()["results"]
            == []
        )
        assert (
            api.get(f"/api/v1/models/tenancy.environment/?project={w.b.project['id']}").json()[
                "results"
            ]
            == []
        )
    assert world_snapshot(w) == before, "a refused request changed the world"
    assert list(SavedFilter.objects.order_by("pk").values()) == saved_before
    assert list(NavigationEntry.objects.order_by("pk").values()) == pins_before
    assert list(InterfacePreference.objects.order_by("pk").values()) == preferences_before
    successes_after = (
        AuditEvent.objects.filter(
            actor__in=[w.a.dev.pk, w.proj_user.pk, w.a.sa["id"]], outcome="success"
        )
        .exclude(action__in=["list.exported", "mfa.trust_forgotten"])  # own-account only
        .count()
    )
    assert successes_after == successes_before, "a swept principal recorded a successful change"
    assert AuditEvent.objects.filter(action="list.exported").exists()
    with capsys.disabled():
        print(
            f"\nA01 sweep: {len(covered)} routes x {len(METHODS)} methods x {len(principals)}"
            f" principals ({requests} requests incl. list filters): {sorted(covered)}"
        )


# --- 2. idempotency ----------------------------------------------------------------------------


@rolled_back
def test_duplicate_request_resolves_to_one_operation_and_changed_body_conflicts(world: World):
    w = world
    env, api = w.a.envs["prod"], w.a.dev_api
    first = w.create_operation(api, env, "once", key="dup-1")
    assert first.status_code == 202
    operation_id = first.json()["id"]

    again = w.create_operation(api, env, "once", key="dup-1")
    assert (again.status_code, again.json()["id"]) == (202, operation_id)  # replay = first response
    assert again["Location"] == first["Location"]

    changed = w.create_operation(api, env, "something else", key="dup-1")
    assert changed.status_code == 409
    assert operation_id not in changed.content.decode()

    listed = [o["id"] for o in ok(w.admin_api.get("/api/v1/models/operations.operation/"))]
    assert listed.count(operation_id) == 1 and len(listed) == 3  # A's, B's and this one
    assert len(audit_events("operation.created", target_id=operation_id)) == 1
    # keys belong to the principal: another user's first use of "dup-1" is a new operation
    other = w.create_operation(w.b.dev_api, w.b.envs["prod"], "once", key="dup-1")
    assert (other.status_code, other.json()["id"] != operation_id) == (202, True)


# --- 3. approval bound to the plan -------------------------------------------------------------


@integration
@committed
def test_changed_plan_invalidates_the_approval_and_the_workflow_does_not_run_on_it(
    world: World, reap, start_worker
):
    w = world
    operation_id = w.new_operation(w.admin_api, w.a.envs["prod"], "v1")  # the admin is principal
    wf = workflow_of(operation_id)
    assert dispatch_once().returncode == 0
    start_worker()
    wait_phase(wf, "waiting")

    assert approve(w.admin_api, operation_id, 1).status_code == 200  # explicit self-approval
    assert detail(w, operation_id)["state"] == "queued"
    # revise_plan has no endpoint yet, so it is called as a service (as its principal)
    revision = approvals.revise_plan(
        w.admin, Operation.objects.get(pk=operation_id), {"message": "v2"}
    )
    assert revision.number == 2
    now = detail(w, operation_id)
    assert (now["state"], now["plan_revision"]) == ("waiting_for_approval", 2)
    (old,) = now["approvals"]
    assert (old["valid"], old["invalidation_reason"], old["plan_revision"]) == (
        False,
        "plan_revised",
        1,
    )
    assert approve(w.admin_api, operation_id, 1).status_code == 409  # revision 1 is not the latest

    dispatch_once()  # delivers the signal of the old approval to the waiting workflow
    wait_until(lambda: len(rejections()) == 1, "rejection of the old approval")
    (rejected,) = rejections()
    assert (rejected.outcome, rejected.detail["reason"]) == ("denied", "invalidated")
    assert rejected.target_id == operation_id
    wait_phase(wf, "waiting")
    assert detail(w, operation_id)["state"] == "waiting_for_approval"
    assert result_of(w, operation_id) is None
    assert activities_run(wf) == ["load_authority"]  # never began execution

    assert (
        approve(w.admin_api, operation_id, 2).status_code == 200
    )  # a fresh approval of revision 2
    dispatch_once()
    assert outcome(wf) == "succeeded"
    assert detail(w, operation_id)["state"] == "succeeded"
    assert activities_run(wf) == ["load_authority", *FULL_RUN]
    assert result_of(w, operation_id) == {"echo": "v2"}  # the revised plan ran, not the old one
    assert len(run_ids(wf)) == 1 and len(rejections()) == 1


# --- 4. worker restart during the approval wait ------------------------------------------------


@integration
@committed
def test_worker_killed_during_the_approval_wait_then_the_operation_completes_once(
    world: World, reap, start_worker
):
    w = world
    operation_id = w.new_operation(w.a.dev_api, w.a.envs["prod"], "hi")
    wf = workflow_of(operation_id)
    assert dispatch_once().returncode == 0
    first = start_worker()
    wait_phase(wf, "waiting")
    first.kill()  # SIGKILL while it waits for the approval
    first.wait(timeout=30)
    assert activities_run(wf) == []
    start_worker()

    assert approve(w.admin_api, operation_id).status_code == 200
    dispatch_once()  # the approval signal
    assert outcome(wf) == "succeeded"
    assert detail(w, operation_id)["state"] == "succeeded"
    assert activities_run(wf) == FULL_RUN  # every step exactly once
    assert result_of(w, operation_id) == {"echo": "hi"}
    assert len(run_ids(wf)) == 1
    assert rejections() == []


# --- 5. revoked approver role ------------------------------------------------------------------


@integration
@committed
def test_approver_revoked_before_the_worker_executes_the_operation_does_not_run(
    world: World, reap, start_worker
):
    w = world
    operation_id = w.new_operation(w.a.dev_api, w.a.envs["prod"], "hi")
    wf = workflow_of(operation_id)
    dispatch_once()  # starts the workflow; no worker is running yet
    assert approve(w.approver_api, operation_id).status_code == 200
    assert detail(w, operation_id)["state"] == "queued"
    dispatch_once()  # the signal waits in the workflow's history
    ok(
        w.admin_api.delete(f"/api/v1/models/accounts.grant/{w.grant_id(w.approver.pk)}"), 204
    )  # revoke the approver
    assert approve(w.approver_api, operation_id).status_code == 404  # no grant: out of scope

    start_worker()  # only now does anything execute
    wait_until(lambda: len(rejections()) == 1, "audited rejection")
    (rejected,) = rejections()
    assert (rejected.outcome, rejected.actor_id, rejected.detail["reason"]) == (
        "denied", None, "approver_not_authorised"
    )  # fmt: skip
    assert (rejected.target_type, rejected.target_id) == ("operations.operation", operation_id)
    assert rejected.client_id == w.a.client["id"]
    wait_phase(wf, "waiting")
    now = detail(w, operation_id)
    assert (now["state"], now["approvals"][0]["valid"]) == ("queued", False)
    assert result_of(w, operation_id) is None
    assert activities_run(wf) == ["load_authority"]  # execution never began

    # explicit outcome: it waits for a valid approver; another administrator can still approve it
    assert approve(w.admin_api, operation_id).status_code == 200
    dispatch_once()
    assert outcome(wf) == "succeeded"
    assert activities_run(wf) == ["load_authority", *FULL_RUN]
    assert result_of(w, operation_id) == {"echo": "hi"}


# --- 5b. expired approval ------------------------------------------------------------------------


@integration
@committed
def test_expired_approval_does_not_run_and_a_fresh_one_does(world: World, reap, start_worker):
    w = world
    operation_id = w.new_operation(w.a.dev_api, w.a.envs["prod"], "hi")
    wf = workflow_of(operation_id)
    dispatch_once()
    assert approve(w.admin_api, operation_id).status_code == 200
    dispatch_once()  # the signal waits in the workflow's history
    # An approval lasts 24 hours, so the setup moves its expiry into the past (the one ORM write).
    Approval.objects.update(expires_at=timezone.now() - timedelta(seconds=1))

    start_worker()
    wait_until(lambda: len(rejections()) == 1, "audited rejection")
    assert rejections()[0].detail["reason"] == "expired"
    wait_phase(wf, "waiting")
    now = detail(w, operation_id)
    assert (now["state"], now["approvals"][0]["valid"]) == ("queued", False)
    assert activities_run(wf) == ["load_authority"] and result_of(w, operation_id) is None

    assert approve(w.admin_api, operation_id).status_code == 200  # replaces the expired approval
    dispatch_once()
    assert outcome(wf) == "succeeded"
    assert activities_run(wf) == ["load_authority", *FULL_RUN]
    assert result_of(w, operation_id) == {"echo": "hi"}


# --- 6. expired token and revoked grant --------------------------------------------------------


def listed_names(api: APIClient, path: str) -> list[str]:
    return [row["name"] for row in ok(api.get(model_url(path)))]


@rolled_back
def test_expired_or_revoked_token_is_401(world: World):
    w = world
    sa = w.a.sa["id"]
    soon = (timezone.now() + timedelta(seconds=3)).isoformat()
    token = ok(
        w.admin_api.post(
            "/api/v1/models/accounts.apitoken/",
            {"service_account": sa, "expires_at": soon},
            format="json",
        ),
        201,
    )
    short = bearer_client(token["token"])
    assert listed_names(short, "clients") == [w.a.client["name"]]  # valid while it lasts
    time.sleep(3.5)
    expired = short.get("/api/v1/models/tenancy.client/")
    assert (expired.status_code, expired["WWW-Authenticate"]) == (401, "Bearer")
    assert w.a.client["name"] not in expired.content.decode()

    other = ok(
        w.admin_api.post(
            "/api/v1/models/accounts.apitoken/", {"service_account": sa}, format="json"
        ),
        201,
    )
    assert bearer_client(other["token"]).get("/api/v1/models/tenancy.client/").status_code == 200
    ok(w.admin_api.delete(token_url(other["id"])), 204)
    assert bearer_client(other["token"]).get("/api/v1/models/tenancy.client/").status_code == 401
    assert (
        w.a.sa_api.get("/api/v1/models/tenancy.client/").status_code == 200
    )  # the first token is untouched


@rolled_back
def test_revoked_grant_removes_the_developer_and_their_service_account_from_the_data(world: World):
    w = world
    a_client, a_op = w.a.client["id"], w.a.operation_id
    for api in (w.a.dev_api, w.a.sa_api):
        assert listed_names(api, "clients") == [w.a.client["name"]]
        assert api.get(f"/api/v1/models/operations.operation/{a_op}").status_code == 200

    revoked = w.grant_id(w.a.dev.pk)  # the developer's own client grant
    ok(w.admin_api.delete(f"/api/v1/models/accounts.grant/{revoked}"), 204)

    for who, api in {"developer": w.a.dev_api, "their service account": w.a.sa_api}.items():
        for path in ("clients", "projects", "environments"):
            assert api.get(model_url(path)).status_code == 403, (who, path)
        assert ok(api.get(model_url("operations"))) == [], who
        assert api.get(f"/api/v1/models/tenancy.client/{a_client}").status_code == 403, who
        assert api.get(f"/api/v1/models/operations.operation/{a_op}").status_code == 404, who
        assert w.create_operation(api, w.a.envs["prod"]).status_code == 400, who  # unknown target
    # the token itself still authenticates (the service account is active): it just sees nothing
    assert w.a.sa_api.get("/api/v1/models/operations.operation/").status_code == 200
    # nobody else lost anything
    assert listed_names(w.proj_api, "projects") == [w.a.project["name"]]
    assert listed_names(w.b.dev_api, "clients") == [w.b.client["name"]]
    assert listed_names(w.b.sa_api, "clients") == [w.b.client["name"]]
    (event,) = audit_events("grant.revoked")
    assert (event.actor_id, event.target_id) == (w.admin.pk, str(revoked))


# --- A12: self-approval is explicit, audited, and gives nobody else authority --------------------


@rolled_back
def test_a12_self_approval_is_explicit_audited_and_confers_nothing_on_others(world: World):
    w = world
    own = w.new_operation(w.admin_api, w.a.envs["prod"], "mine")
    devs = w.new_operation(w.a.dev_api, w.a.envs["prod"], "theirs")
    for operation_id in (own, devs):  # creating never approves
        now = detail(w, operation_id)
        assert (now["state"], now["approvals"]) == ("waiting_for_approval", [])

    for who, api in {
        "developer": w.a.dev_api,
        "project user": w.proj_api,
        "service account": w.a.sa_api,
    }.items():
        assert approve(api, own).status_code == 403, who
    assert approve(w.a.dev_api, devs).status_code == 403  # not even their own operation
    assert approve(w.b.dev_api, own).status_code == 404  # out of scope: not even a 403

    assert approve(w.admin_api, own).status_code == 200
    now = detail(w, own)
    assert (now["state"], now["approvals"][0]["approver"], now["approvals"][0]["valid"]) == (
        "queued", w.admin.pk, True
    )  # fmt: skip
    (granted,) = audit_events("approval.granted")
    assert (granted.actor_id, granted.target_id, granted.outcome) == (w.admin.pk, own, "success")
    assert (granted.detail, granted.client_id) == ({"plan_revision": 1}, w.a.client["id"])
    denied = audit_events("approval.denied")
    assert Counter(e.actor_id for e in denied) == Counter(
        [w.a.dev.pk, w.a.dev.pk, w.proj_user.pk, w.a.sa["id"]]
    )
    assert {e.outcome for e in denied} == {"denied"}
    assert detail(w, devs)["state"] == "waiting_for_approval"  # the admin's yes covered only hers


# --- A05 (the M02 slice): a stale holder is fenced out at the database ---------------------------


@rolled_back
def test_a05_m02_slice_expired_lease_fences_the_old_holder_and_needs_reconciliation(world: World):
    # Service-level: there is no API for leases and no execution boundary before M04 (the agent).
    w = world
    old = Operation.objects.get(pk=w.a.operation_id)
    new = Operation.objects.get(pk=w.new_operation(w.a.dev_api, w.a.envs["prod"], "next"))
    resource = f"environment:{w.a.envs['prod']['id']}"
    generation = leases.acquire(old, [resource], timedelta(minutes=5))[resource]
    assert leases.check_fence(resource, generation)

    assert leases.expire_leases(timezone.now() + timedelta(minutes=6)) == 1
    assert not leases.check_fence(resource, generation)  # the old holder is fenced out
    with pytest.raises(leases.LeaseConflict):  # and nobody proceeds until a human reconciles
        leases.acquire(new, [resource], timedelta(minutes=5))
    with pytest.raises(PermissionDenied):
        leases.reconcile(w.a.dev, resource, "looks fine")
    leases.reconcile(w.admin, resource, "checked by hand")
    newer = leases.acquire(new, [resource], timedelta(minutes=5))[resource]
    assert newer > generation
    assert leases.check_fence(resource, newer) and not leases.check_fence(resource, generation)
    assert [e.outcome for e in audit_events("lease.reconciled")] == ["denied", "success"]
    assert len(audit_events("lease.expired")) == 1


# --- 7. two live dispatchers on one backlog (P14 carry-forward) -----------------------------------


@pytest.fixture
def start_dispatcher(
    tmp_path: Path,
) -> Iterator[Callable[[], tuple[subprocess.Popen[bytes], Path]]]:
    started: list[tuple[subprocess.Popen[bytes], Any]] = []

    def start() -> tuple[subprocess.Popen[bytes], Path]:
        log = tmp_path / f"dispatcher-{len(started)}.log"
        handle = log.open("wb")
        proc = subprocess.Popen(
            [sys.executable, "manage.py", "run_dispatcher"],  # long-running mode
            cwd=PLATFORM_DIR,
            env=dispatcher_env(),
            stdout=subprocess.DEVNULL,
            stderr=handle,
        )
        started.append((proc, handle))
        return proc, log

    yield start
    for proc, handle in started:
        proc.kill()
        proc.wait(timeout=30)
        handle.close()


@contextmanager
def outbox_locked() -> Iterator[None]:
    """Hold a lock that parks every dispatcher at its first poll; releasing it starts the race."""
    s = connection.settings_dict
    with psycopg.connect(
        host=s["HOST"],
        port=s["PORT"] or 5432,
        dbname=s["NAME"],
        user=s["USER"],
        password=s["PASSWORD"],
    ) as conn:
        conn.execute("LOCK TABLE operations_outboxevent IN EXCLUSIVE MODE")
        yield


def waiting_on_outbox() -> int:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'"
            " AND query LIKE '%operations_outboxevent%'"
        )
        return int(cursor.fetchone()[0])


def runs_per_workflow(since: str, expect: int) -> dict[str, int]:
    client = temporal()

    async def listing() -> dict[str, int]:
        counts: dict[str, int] = {}
        query = f'WorkflowType = "OperationWorkflow" AND StartTime > "{since}"'
        async for found in client.list_workflows(query):
            counts[found.id] = counts.get(found.id, 0) + 1
        return counts

    counts: dict[str, int] = run_async(listing())
    deadline = time.monotonic() + 30
    while len(counts) < expect and time.monotonic() < deadline:
        time.sleep(0.5)
        counts = run_async(listing())
    return counts


@integration
@committed
def test_two_live_dispatchers_on_one_backlog_deliver_every_event_exactly_once(
    world: World, reap, start_dispatcher, tmp_path: Path
):
    w = world
    since = (timezone.now() - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    # All starts are created before any approval, so a signal is never claimed while its own
    # start is still in flight (that would be a legitimate retry, not a duplicate).
    ids = [w.new_operation(w.a.dev_api, w.a.envs["staging"], f"bulk-{i}") for i in range(40)]
    for operation_id in ids:
        assert approve(w.admin_api, operation_id).status_code == 200
    expected = OutboxEvent.objects.count()
    assert expected == 2 + 40 + 40  # the world's two operations, then 40 starts and 40 signals

    with outbox_locked():
        procs = [start_dispatcher(), start_dispatcher()]
        wait_until(lambda: waiting_on_outbox() >= 2, "both dispatchers waiting on the backlog", 60)
    # released together: both race for the same oldest event, row locks (SKIP LOCKED) split it
    wait_until(
        lambda: not OutboxEvent.objects.filter(delivered_at=None).exists(), "empty outbox", 180
    )
    for proc, _ in procs:
        proc.send_signal(signal.SIGTERM)
    assert [proc.wait(timeout=60) for proc, _ in procs] == [0, 0]  # clean stop, no crash

    events = list(OutboxEvent.objects.all())
    assert len(events) == expected and all(e.delivered_at for e in events)
    assert {(e.attempts, e.note, e.last_error) for e in events} == {(0, "", "")}
    for _, log in procs:
        text = log.read_text(errors="replace")
        assert "not delivered" not in text and "Traceback" not in text, text[-500:]

    counts = runs_per_workflow(since, expect=2 + 40)
    for event in events:
        assert counts[event.payload["workflow_id"]] == 1  # one run per workflow id
    pids: set[str] = set()
    for operation_id in ids:
        history = run_async(
            temporal().get_workflow_handle(workflow_of(operation_id)).fetch_history()
        )
        signals = [
            e for e in history.events if e.HasField("workflow_execution_signaled_event_attributes")
        ]
        assert len(signals) == 1, (
            f"{operation_id}: the approval signal was delivered {len(signals)} times"
        )
        pids.add(signals[0].workflow_execution_signaled_event_attributes.identity.split("@")[0])
    print(
        f"signals delivered by dispatcher pids {sorted(pids)} (started {[p.pid for p, _ in procs]})"
    )
    assert pids == {str(proc.pid) for proc, _ in procs}, "one dispatcher did all the work"


# --- 8. guardrails ------------------------------------------------------------------------------


def test_guardrails_stay_green():
    """The import contracts (also run by CI's lint job). No file size limit (owner, 11 Nov 2026)."""
    env = os.environ | {"PYTHONPATH": "platform"}
    imports = subprocess.run(
        [str(Path(sys.executable).parent / "lint-imports")],
        cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=300,
    )  # fmt: skip
    assert imports.returncode == 0 and "0 broken" in imports.stdout, imports.stdout[-1500:]
