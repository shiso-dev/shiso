"""U5q: what the project workspace, the server workspace and Attention read costs the same number
of queries with 2 children as with 10 (owner rule: no per-row queries)."""

import uuid
from collections.abc import Callable
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from base.tenancy.models import Client, Project
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tests.u5c1_isolation_helpers import env
from fleet.agents.models import Host
from fleet.operations.models import Operation
from fleet.tests.agents_helpers import make_agent, make_host, make_operation
from fleet.tests.operations_helpers import set_state

from .u5c1_isolation_helpers import Site

pytestmark = pytest.mark.django_db
PAGE = "page_size=100"


def acme_project() -> Project:
    return Project.objects.create(client=Client.objects.create(name="Acme", slug="acme"), name="P")


def queries(path: str, user: Any) -> tuple[int, int]:
    """(queries, rows listed; 0 for a detail page)"""
    api = api_as(user)
    assert api.get(path).status_code == 200  # fills the per-process caches
    with CaptureQueriesContext(connection) as captured:
        response = api.get(path)
    assert response.status_code == 200
    return len(captured), response.json().get("count", 0)


def stays_constant(grow: Callable[[int], None], paths: dict[str, str], user: Any) -> None:
    """`grow(n)` makes n more children; each path costs the same number of queries at 2 and 10."""
    grow(2)
    before = {name: queries(path, user) for name, path in paths.items()}
    grow(8)
    after = {name: queries(path, user) for name, path in paths.items()}
    assert {n: q for n, (q, _) in after.items()} == {n: q for n, (q, _) in before.items()}, (
        before,
        after,
    )
    # The extra children really are on the page the queries were counted for.
    assert all(after[n][1] > before[n][1] for n in paths if before[n][1]), (before, after)


def test_project_workspace_query_count_is_fixed():
    user = make_admin("u5q-project")
    project = acme_project()
    site = Site()

    def grow(count: int) -> None:
        for _ in range(count):
            child = env(project, f"E-{uuid.uuid4().hex[:6]}", "staging")
            site.database(f"db-{child.pk}", child)

    stays_constant(
        grow,
        {
            "project": f"/api/v1/models/tenancy.project/{project.pk}",
            "environments": f"/api/v1/models/tenancy.environment/?project={project.pk}&{PAGE}",
        },
        user,
    )


def test_server_workspace_query_count_is_fixed():
    user = make_admin("u5q-server")
    project = acme_project()
    site = Site()
    runtime = site.add("runtime", "odoo")

    def grow(count: int) -> None:
        for _ in range(count):
            child = env(project, f"E-{uuid.uuid4().hex[:6]}", "staging")
            db = site.database(f"db-{child.pk}", child)
            site.link("serves", runtime, db)

    stays_constant(
        grow,
        {
            "host": f"/api/v1/models/agents.host/{site.host.pk}",
            "resources": f"/api/v1/models/discovery.resource/?host={site.host.pk}&{PAGE}",
        },
        user,
    )


def test_attention_query_count_is_fixed():
    user = make_admin("u5q-attention")
    project = acme_project()

    def grow(count: int) -> None:
        for _ in range(count):
            env(project, f"E-{uuid.uuid4().hex[:6]}")
            host: Host = make_host(enrolled=True)
            make_agent(host=host, last_seen=None)  # never seen: offline
            operation: Operation = make_operation()
            set_state(Operation.objects.filter(pk=operation.pk), "failed")

    stays_constant(grow, {"attention": f"/api/v1/attention?{PAGE}"}, user)
