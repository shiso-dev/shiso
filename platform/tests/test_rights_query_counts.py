"""Asking where and what costs no query more: the busiest requests of an administrator and of a
person with two access lines ask the database no more often than the numbers in
`data/rights_query_counts.json`, recorded before the two questions were parted."""

import json
from pathlib import Path
from typing import Any

import pytest
from django.core.cache import cache
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext

from base.accounts.models import Grant, Role
from base.tests.authority_helpers import api_as
from base.tests.authority_helpers import world as world  # noqa: F401
from monitoring.tests.alerts_helpers import make_incident
from source.models import Repository
from tests import rules_world

STORED = Path(__file__).parent / "data" / "rights_query_counts.json"
MODELS = "/api/v1/models/"
LISTS = (
    "tenancy.client", "tenancy.project", "tenancy.environment", "agents.host",
    "operations.operation", "monitoring.incident", "discovery.resource", "source.repository",
)  # fmt: skip


def people(world: Any) -> dict[str, Any]:
    who = rules_world.people(world)
    rules_world.build(world, who)
    two = who["developer"]
    Grant.objects.create(user=two, role=Role.objects.get(key="operations"), client=world.b)
    for project in (world.a1, world.b1):
        Repository.objects.create(
            project=project, address=f"git@git.example.com:acme/{project.name}.git",
            host="git.example.com", path=project.name,
        )  # fmt: skip
        make_incident(environment=project.environments.order_by("pk")[0], subject=project.name)
    return {"administrator": who["administrator"], "two lines": two}


def requests(world: Any) -> dict[str, tuple[str, str, dict[str, Any]]]:
    repository = Repository.objects.get(project=world.a1).pk
    found: dict[str, tuple[str, str, dict[str, Any]]] = {
        f"list {m}": ("get", f"{MODELS}{m}/", {}) for m in LISTS
    }
    found |= {
        "menu": ("get", "/api/v1/navigation?version=2", {}),
        "attention": ("get", "/api/v1/attention", {}),
        "search": ("get", "/api/v1/search?q=A1-", {}),
        "client form": ("get", f"{MODELS}tenancy.client/{world.a.pk}", {}),
        "project form": ("get", f"{MODELS}tenancy.project/{world.a1.pk}", {}),
        "repository form": ("get", f"{MODELS}source.repository/{repository}", {}),
        "save repository": ("patch", f"{MODELS}source.repository/{repository}", {"use": "main"}),
    }
    return found


def count(user: Any, method: str, url: str, data: dict[str, Any]) -> tuple[int, int]:
    """The queries of one request, after one like it has filled what stays between requests."""
    taken = []
    for _ in range(2):
        cache.clear()
        with transaction.atomic():
            api = api_as(user)
            send = getattr(api, method)
            with CaptureQueriesContext(connection) as queries:
                response = send(url, data, format="json") if data else send(url)
            transaction.set_rollback(True)
        taken.append((response.status_code, len(queries)))
    return taken[1]


@pytest.mark.django_db
def test_the_busiest_requests_ask_no_query_more(world):  # noqa: F811
    who = people(world)
    found = {
        f"{name}: {what}": list(count(user, *request))
        for name, user in who.items()
        for what, request in requests(world).items()
    }
    stored = json.loads(STORED.read_text(encoding="utf-8"))
    print(json.dumps(found))
    assert found.keys() == stored.keys(), json.dumps(found)
    worse = {
        key: f"status and queries {found[key]}, before {stored[key]}"
        for key in found
        if found[key][0] != stored[key][0] or found[key][1] > stored[key][1]
    }
    assert not worse, json.dumps(worse, indent=1)
