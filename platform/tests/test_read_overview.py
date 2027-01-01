"""U3c D: one scoped attention source, constant queries and safe detail summaries."""

import json
from datetime import timedelta
from unittest.mock import patch

import pytest
from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient

from backup.models import Backup, BackupCopy
from backup.tests.enterprise_helpers import backed_up
from base.accounts.models import Grant, Role
from base.backup_storage.models import Destination
from base.tenancy.models import Environment, Project
from base.tests.invitations_grants_helpers import api_as, make_user
from base.tests.runner_helpers import last_run as last_run
from discovery.models import DriftProposal, Resource
from discovery.tests.discovery_access_helpers import seed_resource
from discovery.tests.list_endpoints_helpers import seed_page
from discovery.tests.m02_world import world as world
from fleet.agents import tools
from fleet.operations.models import Operation
from fleet.tests.agents_helpers import make_agent, make_host
from fleet.tests.operations_helpers import set_state
from monitoring.tests.alerts_helpers import make_incident
from source.models import Repository

pytestmark = pytest.mark.django_db


def test_counts_and_latest_operation_use_only_caller_scope(world):
    api = world.proj_api
    data = api.get(f"/api/v1/models/tenancy.client/{world.a.client['id']}").json()
    assert data["project_count"] == 1 and data["environment_count"] == 2
    hidden_project = Project.objects.create(client_id=world.a.client["id"], name="hidden-project")
    hidden_env = Environment.objects.create(
        project=hidden_project, client_id=world.a.client["id"], name="hidden-env", kind="production"
    )
    world.new_operation(world.admin_api, {"id": hidden_env.pk}, "hidden-operation")
    after = api.get(f"/api/v1/models/tenancy.client/{world.a.client['id']}").json()
    assert after["project_count"] == 1 and after["environment_count"] == 2
    assert after["attention_count"] == data["attention_count"]
    env_url = f"/api/v1/models/tenancy.environment/{world.a.envs['staging']['id']}"
    summary = api.get(env_url).json()["summary"]
    assert summary["latest_operation"]["id"] == world.a.operation_id
    assert "hidden-" not in str(summary) and world.marker not in str(summary)
    assert "summary" not in api.get("/api/v1/models/tenancy.environment/").json()["results"][0]
    items = api.get("/api/v1/attention", {"client": world.a.client["id"]}).json()
    assert after["attention_count"] == items["count"]


def test_consultant_summary_keeps_runtime_selection_and_other_clients_out(world):
    runtime = Resource.objects.get(pk=world.a.resource_id)
    runtime.attributes = {
        "version": {"value": "19.0"},
        "edition": {"value": "enterprise"},
        "db_name": "private-db",
    }
    runtime.save()
    user = make_user("consultant-summary")
    Grant.objects.create(
        user=user,
        role=Role.objects.get(key="functional_consultant"),
        client_id=world.a.client["id"],
    )
    summary = (
        api_as(user)
        .get(f"/api/v1/models/tenancy.environment/{world.a.envs['staging']['id']}")
        .json()["summary"]
    )
    assert summary["runtime"]["version"] == "19.0" and summary["runtime"]["edition"] == "enterprise"
    assert "private-db" not in str(summary) and world.a.host["name"] not in str(summary)
    assert world.marker not in str(summary)


def test_attention_permissions_scoping_and_paging(world):
    api = api_as(world.admin)
    first = api.get("/api/v1/attention", {"page_size": 1}).json()
    assert set(first) == {"count", "next", "previous", "results", "filters", "folded"}
    assert len(first["results"]) == 1 and first["next"]
    second = api.get(first["next"]).json()
    assert api.get(second["previous"]).json() == first
    assert set(first["results"][0]) == {
        "kind", "id", "label", "detail", "status", "tone", "icon", "raised_at", "route",
        "client", "client_name", "count", "list_label", "requested_by", "requested_at",
    }  # fmt: skip
    for params in ({"page_size": 101}, {"cursor": "!!!"}, {"client": "bad"}):
        assert api.get("/api/v1/attention", params).status_code == 400
    assert APIClient().get("/api/v1/attention").status_code == 403
    for role in ("developer", "functional_consultant"):
        user = make_user(f"attention-{role}")
        Grant.objects.create(
            user=user, role=Role.objects.get(key=role), client_id=world.a.client["id"]
        )
        response = api_as(user).get("/api/v1/attention").json()
        assert world.marker not in str(response)
        assert not {"offline_host", "pending_host", "unassigned_database"} & {
            row["kind"] for row in response["results"]
        }
    # `detail` goes with its row, as `label` does: a person of another client gets neither.
    incident = make_incident(environment=Environment.objects.get(pk=world.a.envs["staging"]["id"]))
    seen = api.get("/api/v1/attention", {"page_size": 100}).json()["results"]
    assert any(incident.rule.label in row["detail"] for row in seen)
    other = make_user("attention-other-client")
    Grant.objects.create(
        user=other, role=Role.objects.get(key="developer"), client_id=world.b.client["id"]
    )
    theirs = api_as(other).get("/api/v1/attention", {"page_size": 100}).json()["results"]
    assert str(incident.pk) not in {row["id"] for row in theirs if row["kind"] == "open_incident"}
    assert not any(incident.rule.label in row["detail"] for row in theirs)
    search = {"search": incident.rule.label}
    assert api_as(other).get("/api/v1/attention", search).json()["count"] == 0
    # A denied kind must never query, even when its queryset would return rows.
    from fleet.agents.api import HostViewSet

    with patch.object(
        HostViewSet, "get_queryset", side_effect=AssertionError("forbidden host query")
    ):
        assert world.a.dev_api.get("/api/v1/attention").status_code == 200


def test_attention_query_count_does_not_grow_with_rows(world, django_assert_num_queries):
    api = api_as(world.admin)
    assert api.get("/api/v1/attention").status_code == 200  # notes when scheduled work last ran
    with CaptureQueriesContext(connection) as captured:
        assert api.get("/api/v1/attention").status_code == 200
    for case in ("hosts", "environments", "operations", "resources", "proposals"):
        seed_page(case, world)
    # Populate all operation categories while preserving a waiting operation.
    ids = list(Operation.objects.values_list("pk", flat=True))
    set_state(Operation.objects.filter(pk__in=ids[:20]), "failed")
    set_state(Operation.objects.filter(pk__in=ids[20:40]), "needs_attention")
    assert DriftProposal.objects.count() > 100
    with django_assert_num_queries(len(captured)):
        assert api.get("/api/v1/attention", {"page_size": 100}).status_code == 200


def test_every_attention_kind_uses_plain_labels_and_valid_routes(
    world, last_run, settings, tmp_path
):
    from fleet.agents.models import Host
    from shiso.attention import KINDS

    make_agent(host=Host.objects.get(pk=world.a.host["id"]))
    Resource.objects.filter(environment_id=world.a.envs["staging"]["id"]).update(
        last_seen=timezone.now() - timedelta(hours=1)
    )
    set_state(Operation.objects.filter(pk=world.a.operation_id), "needs_attention")
    set_state(Operation.objects.filter(pk=world.b.operation_id), "failed")
    world.new_operation(world.admin_api, world.a.envs["staging"])
    rejected = world.new_operation(world.admin_api, world.a.envs["staging"], "rejected")
    set_state(Operation.objects.filter(pk=rejected), "rejected")  # the admin is its requester
    candidate = Resource.objects.get(pk=world.a.resource_id)
    candidate.pk, candidate.environment, candidate.state = None, None, "candidate"
    candidate._state.adding = True
    candidate.kind, candidate.identity = "database", "unassigned-attention-database"
    candidate.save()
    staging = Environment.objects.get(pk=world.a.envs["staging"]["id"])
    for kind, isolation in (
        ("runtime", "needs_separation"),
        ("postgres_server", "same_project_not_approved"),
    ):  # an Odoo service and a PostgreSQL server that environments share
        shared = Resource.objects.get(pk=world.a.resource_id)
        shared.pk, shared.environment, shared.state = None, None, "adopted"
        shared._state.adding = True
        shared.kind, shared.identity = kind, f"shared-{kind}"
        member = {
            "environment": staging.pk,
            "project": staging.project_id,
            "client": staging.client_id,
        }
        shared.derived = {"isolation": isolation, "members": [member]}
        shared.save()
    make_incident(environment=staging)
    Backup.objects.create(  # after it the job ran without SHISO
        environment=staging, environment_name=staging.name, project_name="P", client_name="C",
        database_name="acme", step_id="step-1", state=Backup.State.FAILED, error="storage_full",
        started_at=timezone.now(), foreign_at=timezone.now(),
    )  # fmt: skip
    asked = timezone.now() - timedelta(days=30)  # Odoo's last check; and both have one Odoo ID
    live = Environment.objects.get(pk=world.a.envs["prod"]["id"])
    for name, days in (("ended", -1), ("soon", 10)):  # Odoo Enterprise ended, and ends soon
        found = seed_resource(Host.objects.get(pk=world.a.host["id"]), f"enterprise-{name}", live)
        Resource.objects.filter(pk=found.pk).update(kind="database")
        backup = backed_up(live, days, of=found, odoo_id="a" * 64, odoo_checked_at=asked)
    # a program that SHISO could not download, and a server whose old agent cannot get it
    settings.SHISO_AGENT_DIST_DIR, settings.MEDIA_ROOT = tmp_path, tmp_path / "media"
    files = {f"restic-linux-{arch}": {"sha256": "a" * 64, "size": 1} for arch in ("amd64", "arm64")}
    (tmp_path / "manifest.json").write_text(json.dumps({"version": "99.0.0", "files": files}))
    cache.set(tools.STATE, {"reason": "no answer", "at": asked.timestamp()})
    folder = Destination.objects.create(
        name="Folder", client_id=staging.client_id, kind="local", folder="/srv/backups"
    )
    BackupCopy.objects.create(
        backup=backup, destination=folder, state="failed", error="restic_missing"
    )
    Repository.objects.create(  # read before, and not for two days
        project=staging.project, address="https://git.example/a.git",
        reached_at=timezone.now() - timedelta(days=2),
    )  # fmt: skip
    make_host(enrolled=True)  # not heard from: offline
    make_host()  # waiting to enrol
    last_run(timedelta(hours=4))
    rows = world.admin_api.get("/api/v1/attention", {"page_size": 100}).json()["results"]
    assert {row["kind"] for row in rows} == set(KINDS)
    assert all(row["label"] and row["raised_at"] and row["route"].startswith("/") for row in rows)
