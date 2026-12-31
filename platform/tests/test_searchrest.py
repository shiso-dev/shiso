"""searchrest rules 1 and 2: every text a list shows as a column can be searched, and a search
over a relation costs no queries."""

from typing import Any

import pytest
from django.core.exceptions import FieldDoesNotExist
from django.db import connection
from django.test.utils import CaptureQueriesContext

from base.tenancy.models import Client, Environment, Project
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tests.permission_surface_helpers import principal
from base.view_engine.declarations import Field
from base.view_engine.registry import declarations
from discovery.models import Scan
from fleet.operations import services
from fleet.operations.models import Operation, OperationTarget
from fleet.tests.agents_helpers import make_host, make_operation

pytestmark = pytest.mark.django_db

# column -> why no search reads it
EXCEPTIONS = {
    **{
        ("accounts.Role", name): "the level of one permission, not a text of the role"
        for name in (
            "view_inventory_label", "manage_source_label", "approve_prod_change_label",
            "view_logs_label", "add_servers_label", "discover_hosts_label",
            "adopt_inventory_label", "receive_alerts_label", "mail_clear_history_label",
        )
    },
    ("accounts.User", "access"): "a summary of the grants, made row by row",
    ("accounts.User", "status"): "a state, made row by row",
    ("agents.Host", "state_label"): "a state, judged from the last heartbeat",
    ("audit.AuditEvent", "target"): "the name is looked up in the target's own table, row by row",
    ("configuration.Setting", "current"): "a value, read from the setting's own store",
    ("discovery.Candidate", "looks_like"): "a guess, made row by row",
    ("discovery.Candidate", "isolation_label"): "a state, judged row by row",
    ("modules.Module", "origin"): "read from the module's folder",
    ("modules.Module", "state_label"): "a state, judged from the folder",
    ("monitoring.AlertRule", "opens_when"): "a sentence made from the numbers of the rule",
    ("monitoring.Channel", "needs_attention"): "a state, judged from the last delivery",
    ("source.Branch", "newest_commit"): "a link to the commit, searched in the commits",
    ("source.Branch", "used_by"): "the environments the person may see, looked up per page",
    ("source.Commit", "name"): "title and number, which are both searched",
    ("tenancy.Environment", "odoo_version"): "read from the last look at the server",
    ("discovery.Resource", "observation"): "how old the last look is, not a text",
    ("tenancy.Environment", "observation"): "how old the last look is, not a text",
    ("tenancy.Environment", "health_status"): "a state, judged row by row",
    ("tenancy.Project", "environment_health"): "the states of its environments, as dots",
    ("mail.Notification", "state"): "read or unread: a filter",
    ("monitoring.Incident", "count"): "a number",
}  # fmt: skip


def _has_choices(model, name: str) -> bool:
    """A choice column has a filter and a group-by (test_list_order_and_search_rules)."""
    from django.apps import apps

    for candidate in (name, name.removesuffix("_label"), name.removesuffix("_type_label")):
        try:
            return bool(apps.get_model(model)._meta.get_field(candidate).choices)
        except FieldDoesNotExist:
            continue
    return False


def test_every_text_column_can_be_searched() -> None:
    from base.view_engine.conditions import column_of

    missing = []
    for model, views in sorted(declarations().items()):
        if views.list is None or model.startswith("sample_extension"):
            continue
        fields = views.list_serializer().fields
        visible = set(fields)
        searched = {
            column_of(lookup, fields, visible)
            for lookup in views.list.search
            if lookup in views.view().search_fields
        }
        for column in views.list.children:
            if not isinstance(column, Field) or column.widget in ("number", "time"):
                continue
            name = column.field
            if name in searched or _has_choices(model, name) or (model, name) in EXCEPTIONS:
                continue
            missing.append((model, name))
    assert missing == []


def test_the_exceptions_are_still_columns() -> None:
    shown = {
        (model, column.field)
        for model, views in declarations().items()
        if views.list is not None
        for column in views.list.children
        if isinstance(column, Field)
    }
    assert set(EXCEPTIONS) - shown == set()


def _rows(api: Any, model: str, query: str) -> list[dict[str, Any]]:
    response = api.get(f"/api/v1/models/{model}/?{query}")
    assert response.status_code == 200, response.content
    rows: list[dict[str, Any]] = response.json()["results"]
    return rows


def test_projects_are_found_by_their_client() -> None:
    client = Client.objects.create(name="Al Noor", slug="al-noor")
    Project.objects.create(name="Books", client=client)
    api = api_as(make_admin())
    for query in ("search=Al+Noor", "search=noor&search_field=client__name"):
        assert [r["name"] for r in _rows(api, "tenancy.project", query)] == ["Books"]


def _operation(world, admin, key: str, env: str) -> Operation:
    operation, _ = services.create_operation(
        admin,
        action_type="noop.echo",
        action_version=1,
        targets=[{"type": "environment", "id": world.envs[env].pk}],
        arguments={"message": "search"},
        idempotency_key=key,
    )
    return operation


def test_operations_are_found_by_the_words_of_their_columns(world) -> None:
    admin = make_admin("search-admin")
    _operation(world, admin, "a", "A1-stg")
    _operation(world, admin, "b", "B1-stg")
    api = api_as(admin)
    name_a, name_b = (world.envs[key].name for key in ("A1-stg", "B1-stg"))
    assert name_a != name_b
    for query in ("search=echo", "search=echo&search_field=summary"):
        assert len(_rows(api, "operations.operation", query)) == 2
    for field in ("summary", "targets"):
        found = _rows(api, "operations.operation", f"search={name_a}&search_field={field}")
        assert len(found) == 1
    assert (
        len(_rows(api, "operations.operation", "search=search-admin&search_field=requester")) == 2
    )
    # the raw stored words are not what the person reads
    assert _rows(api, "operations.operation", "search=noop&search_field=summary") == []


def test_a_search_says_nothing_about_a_name_the_person_may_not_see(world) -> None:
    admin = make_admin("search-rights")
    operation, _ = services.create_operation(
        admin,
        action_type="noop.echo",
        action_version=1,
        targets=[{"type": "environment", "id": world.envs["A1-stg"].pk}],
        arguments={"message": "search"},
        idempotency_key="hidden-host",
    )
    # a second target whose name a person without the right to discover hosts is never shown
    OperationTarget.objects.create(operation=operation, target_host=make_host("secretbox"))
    query = "search=secretbox&search_field=targets"
    seen = _rows(api_as(admin), "operations.operation", query)
    assert [row["id"] for row in seen] == [str(operation.pk)]
    api = api_as(principal(world, "functional_consultant"))
    assert _rows(api, "operations.operation", query) == []


def test_every_offered_search_runs() -> None:
    api = api_as(make_admin("search-every"))
    for model, views in sorted(declarations().items()):
        if views.list is None or model.startswith("sample_extension"):
            continue
        offered = [key for key in views.list.search if key in views.view().search_fields]
        for query in ("search=zz", *(f"search=zz&search_field={key}" for key in offered)):
            response = api.get(f"/api/v1/models/{model.lower()}/?{query}")
            assert response.status_code == 200, (model, query, response.status_code)


@pytest.mark.parametrize(
    ("model", "plain", "relation"),
    [
        ("tenancy.project", "search=P&search_field=name", "search=Al&search_field=client__name"),
        ("operations.operation", "", "search=echo"),
    ],
)
def test_a_search_over_a_relation_costs_no_more_queries(model, plain, relation) -> None:
    admin = make_admin("search-count")
    client = Client.objects.create(name="Al Noor", slug="al-noor")
    projects = [Project.objects.create(name=f"P{n}", client=client) for n in range(50)]
    envs = [
        Environment.objects.create(name="env", kind="staging", project=p, client=client)
        for p in projects
    ]
    for n, env in enumerate(envs):
        services.create_operation(
            admin,
            action_type="noop.echo",
            action_version=1,
            targets=[{"type": "environment", "id": env.pk}],
            arguments={"message": "count"},
            idempotency_key=f"count-{n}",
        )
    api = api_as(admin)
    _rows(api, model, plain)  # warm the caches
    counts = []
    for query in (plain, relation):
        with CaptureQueriesContext(connection) as queries:
            assert _rows(api, model, query)
        counts.append(len(queries))
    assert counts[1] <= counts[0], counts


def test_an_old_scan_reason_is_read_without_its_password(world) -> None:
    """Rule 8: a reason stored before texts were masked."""
    admin = make_admin("search-scan")
    host = make_host()
    scan = Scan.objects.create(operation=make_operation(), host=host, state=Scan.State.FAILED)
    Scan.objects.filter(pk=scan.pk).update(reason="could not connect: password=hunter2")
    [shown] = _rows(api_as(admin), "discovery.scan", "")
    assert shown["reason"] == "could not connect: password=***"
