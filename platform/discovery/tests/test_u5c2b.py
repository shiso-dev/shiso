"""U5c2b: the server workspace's groups and order, resource members and wording, workspace
creation and parent-first routes, and the landing after a server's first scan."""

from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from base.accounts.models import Grant, Role
from base.tests.discovery_access_helpers import set_developer_level
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.view_engine.checks import validate
from base.view_engine.registry import declarations
from discovery.derive import derive
from discovery.workspace import (
    FOUND,
    GROUPS,
    ODOO,
    POSTGRES,
    PROXY,
    isolation_label,
    workspace_rank,
)
from fleet.operations.models import Operation
from fleet.tests.agents_helpers import make_host

from .u5c1_isolation_helpers import K, Site
from .u5c2b_helpers import Shared, scan_by

pytestmark = pytest.mark.django_db
PAGE = "page_size=100"


@pytest.fixture
def shared() -> Shared:
    return Shared()


def groups_of(user: Any, host_id: int) -> dict[str, dict[str, Any]]:
    response = api_as(user).get(f"/api/v1/models/discovery.resource/?host={host_id}&{PAGE}")
    assert response.status_code == 200
    return {row["name"]: row for row in response.json()["results"]}


def test_each_kind_and_a_candidate_has_its_workspace_group(shared):
    rows = groups_of(make_admin("u5c2b-groups"), shared.site.host.pk)
    group = {name: row["workspace_group"] for name, row in rows.items()}
    assert group == {
        "pg-main": POSTGRES,
        "acme_prod": POSTGRES,
        "beta_prod": POSTGRES,
        "acme_stg": POSTGRES,
        "odoo-mixed": ODOO,
        "odoo-own": ODOO,
        "nginx": PROXY,
        "found_db": FOUND,
        "old-odoo": "",  # rejected: not part of what runs on the server
    }
    assert GROUPS == (ODOO, POSTGRES, PROXY, FOUND)
    assert rows["odoo-mixed"]["kind_label"] == "Odoo service"
    assert rows["found_db"]["state_label"] == "Not adopted"


def test_problem_items_rank_before_the_rest(shared):
    rows = groups_of(make_admin("u5c2b-rank"), shared.site.host.pk)
    assert rows["odoo-mixed"]["workspace_rank"] == 0  # needs separation
    assert rows["pg-main"]["workspace_rank"] == 0  # two clients on one PostgreSQL server
    assert rows["odoo-own"]["workspace_rank"] == 2
    ordered = sorted(
        (r for r in rows.values() if r["workspace_group"] == ODOO),
        key=lambda r: (r["workspace_rank"], r["name"]),
    )
    assert [r["name"] for r in ordered] == ["odoo-mixed", "odoo-own"]
    stale = shared.own
    stale.last_seen = timezone.now() - timedelta(hours=2)
    stale.save()
    shared.proxy.status = {"state": "failed"}
    shared.proxy.save()
    rows = groups_of(make_admin("u5c2b-rank-2"), shared.site.host.pk)
    assert rows["odoo-own"]["workspace_rank"] == 1  # stale observation
    assert rows["nginx"]["workspace_rank"] == 1  # failed
    assert rows["found_db"]["workspace_rank"] == 2


def test_rank_is_judged_from_isolation_then_observation(shared):
    assert workspace_rank(shared.mixed, "fresh") == 0
    assert workspace_rank(shared.own, "offline") == 1
    assert workspace_rank(shared.own, "stale") == 1
    assert workspace_rank(shared.own, "fresh") == 2


def test_isolation_wording_follows_the_spec(shared):
    pg, own, mixed = shared.pg, shared.own, shared.mixed
    assert isolation_label(own) == "Own Odoo service"
    assert isolation_label(mixed) == "Needs separation"
    assert isolation_label(pg) == "Needs separation"  # two projects of two clients
    assert isolation_label(shared.proxy) is None
    unknown = shared.site.runtime("odoo-new")
    derive(shared.site.scan, [unknown])
    unknown.refresh_from_db()
    assert isolation_label(unknown) == "Not known yet"
    same = Site(shared.site.host)
    one = same.database("one", shared.acme_prod)
    two = same.database("two", shared.acme_stg)
    server = same.add(K.POSTGRES_SERVER, "pg-pair")
    same.link("on_server", one, server)
    same.link("on_server", two, server)
    derive(same.scan, [server])
    server.refresh_from_db()
    assert isolation_label(server) == "Same project and host, not approved"


def test_members_are_names_and_a_scoped_developer_sees_only_their_own(shared):
    set_developer_level("all")
    developer = make_user("u5c2b-dev")
    Grant.objects.create(user=developer, role=Role.objects.get(key="developer"), client=shared.acme)
    url = f"/api/v1/models/discovery.resource/{shared.mixed.pk}"
    admin_members = api_as(make_admin("u5c2b-members")).get(url).json()["members"]
    assert {m["name"] for m in admin_members} == {"Acme ERP / production", "Beta ERP / production"}
    assert all(m["type"] == "environment" and m["project"] for m in admin_members)
    seen = api_as(developer).get(url)
    assert seen.status_code == 200, seen.content
    assert [m["name"] for m in seen.json()["members"]] == ["Acme ERP / production"]
    assert "Beta" not in seen.content.decode()
    listed = api_as(developer).get(
        f"/api/v1/models/discovery.resource/?host={shared.site.host.pk}&{PAGE}"
    )
    assert "Beta ERP" not in listed.content.decode()


def test_members_are_absent_where_the_kind_has_none(shared):
    row = (
        api_as(make_admin("u5c2b-none"))
        .get(f"/api/v1/models/discovery.resource/{shared.db_acme.pk}")
        .json()
    )
    assert row["members"] is None
    assert [e["name"] for e in row["environment_link"]] == ["Acme ERP / production"]


def test_an_environment_shows_the_sharing_state_of_its_service_and_server(shared):
    data = api_as(make_admin("u5c2b-sharing")).get(
        f"/api/v1/models/tenancy.environment/{shared.acme_prod.pk}"
    )
    body = data.json()
    assert (body["runtime_sharing"], body["server_sharing"]) == (
        "Needs separation",
        "Needs separation",
    )
    assert {r["name"] for r in body["sharing_resources"]} == {"odoo-mixed", "pg-main"}
    assert all(r["host"] == shared.site.host.pk for r in body["sharing_resources"])
    quiet = api_as(make_admin("u5c2b-sharing-2")).get(
        f"/api/v1/models/tenancy.environment/{shared.acme_stg.pk}"
    )
    assert quiet.json()["runtime_sharing"] == "Own Odoo service"
    assert quiet.json()["server_sharing"] is None


def test_workspace_declarations_reach_the_browser_as_meaning():
    admin = api_as(make_admin("u5c2b-views"))
    project_view = admin.get("/api/v1/views/tenancy.Project").json()
    workspace = project_view["workspace"]
    assert workspace["groups"] == ["production", "staging", "development"]
    assert workspace["create_in_group"] and workspace["show_empty_groups"]
    # One way to add an environment: the stage plus, not a header button (decision 0122).
    assert [a["key"] for a in project_view["actions"] if a["view"] == "create"] == []
    assert not any(
        node.get("action") == "project.new_environment"
        for node in project_view["form"]["children"][0]["children"]
    )
    host = admin.get("/api/v1/views/agents.Host").json()["workspace"]
    assert host["groups"] == list(GROUPS)
    assert (host["parent_filter"], host["group_by"], host["rank"]) == (
        "host",
        "workspace_group",
        "workspace_rank",
    )
    assert not host["create_in_group"]
    parent = admin.get("/api/v1/views/tenancy.Environment").json()["workspace_parent"]
    assert (parent["route"], parent["parent_filter"]) == ("/projects", "project")
    assert admin.get("/api/v1/views/discovery.Resource").json()["workspace_parent"]["route"] == (
        "/hosts"
    )


def test_a_group_plus_needs_a_create_action_and_a_writable_group_field():
    host = declarations()["agents.Host"]
    assert validate(host, declarations()) == []
    assert host.workspace
    broken = replace(host, workspace=replace(host.workspace, create_in_group=True))
    assert "Create in group needs groups and a writable group field." in validate(
        broken, declarations()
    )


def test_a_developer_without_a_create_role_gets_no_group_plus(shared):
    stranger = make_user("u5c2b-reader")
    Grant.objects.create(user=stranger, role=Role.objects.get(key="developer"), client=shared.acme)
    views = api_as(stranger).get("/api/v1/views/tenancy.Environment").json()
    assert not views["create"]["allowed"]


def landing(user: Any, host: Any) -> str | None:
    response = api_as(user).get(
        f"/api/v1/models/discovery.scan/?state=succeeded&ordering=id&page_size=1&host={host.pk}"
    )
    assert response.status_code == 200
    rows = response.json()["results"]
    return rows[0]["landing"] if rows else None


def test_the_person_who_started_the_first_scan_lands_on_the_workspace():
    host, admin, other = make_host(), make_admin("u5c2b-lands"), make_admin("u5c2b-other")
    assert landing(admin, host) is None  # nothing finished yet
    scan_by(host, admin, "running")
    assert landing(admin, host) is None
    scan_by(host, admin)
    assert landing(admin, host) == f"/hosts/{host.pk}?view=workspace"
    assert landing(other, host) is None  # started by someone else


def test_a_second_completed_scan_ends_the_landing():
    host, admin = make_host(), make_admin("u5c2b-second")
    scan_by(host, admin)
    assert landing(admin, host)
    scan_by(host, admin)
    assert landing(admin, host) is None


def test_a_failed_first_scan_does_not_count():
    host, admin = make_host(), make_admin("u5c2b-failed")
    scan_by(host, admin, "failed")
    assert landing(admin, host) is None
    scan_by(host, admin)
    assert landing(admin, host) is not None


def test_environment_links_open_inside_the_project_workspace(shared):
    admin = api_as(make_admin("u5c2b-search"))
    hits = admin.get("/api/v1/search?q=staging").json()["results"]
    hit = next(h for h in hits if h["kind"] == "environment")
    assert hit["route"] == f"/projects/{shared.acme_project.pk}?view=workspace&child={hit['id']}"
    operation = Operation.objects.create(
        principal=make_admin("u5c2b-op"), action_type="noop.echo", action_version=1,
        idempotency_key="u5c2b-op", request_hash="x",
        targets=[{"type": "environment", "id": shared.acme_stg.pk}],
    )  # fmt: skip
    detail = admin.get("/api/v1/models/operations.operation/").json()["results"]
    target = next(o for o in detail if o["id"] == str(operation.pk))["targets"][0]
    assert target["project"] == shared.acme_project.pk


def test_the_attention_route_of_a_stale_environment_is_its_workspace(shared):
    stale = shared.acme_prod
    shared.db_acme.last_seen = timezone.now() - timedelta(hours=3)
    shared.db_acme.save()
    items = api_as(make_admin("u5c2b-attention")).get("/api/v1/attention").json()["results"]
    route = next(i["route"] for i in items if i["kind"] == "stale_environment")
    assert route == f"/projects/{stale.project_id}?view=workspace&child={stale.pk}"


def test_a_server_offers_a_scan_only_to_who_may_and_says_if_it_was_scanned():
    host = make_host("unscanned", enrolled=True)
    admin = api_as(make_admin("u5c2b-scan-admin"))
    row = admin.get(f"/api/v1/models/agents.host/{host.pk}").json()
    assert (row["scanned"], row["actions"]["scan"]) == (False, {"allowed": True})
    scan_by(host, make_admin("u5c2b-scan-by"))
    assert admin.get(f"/api/v1/models/agents.host/{host.pk}").json()["scanned"] is True
    assert admin.get("/api/v1/models/agents.host/").json()["results"][0]["scanned"] is True
    pending = make_host("pending")
    assert not admin.get(f"/api/v1/models/agents.host/{pending.pk}").json()["actions"]["scan"][
        "allowed"
    ]
    set_developer_level("none")
    developer = make_user("u5c2b-scan-dev")
    Grant.objects.create(user=developer, role=Role.objects.get(key="developer"))
    assert api_as(developer).get(f"/api/v1/models/agents.host/{host.pk}").status_code == 403
