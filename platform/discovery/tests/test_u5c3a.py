"""U5c3a: guided and bulk adoption (the preview, all-or-nothing adopting, the permissions around
them), resource links that open the server workspace, and Discovery under Servers (0127)."""

from typing import Any

import pytest
from rest_framework.test import APIClient

from base.accounts.models import Grant, Role, RoleCapability, User
from base.audit.models import AuditEvent
from base.tenancy.models import Environment, Project
from base.tests.invitations_grants_helpers import api_as, make_user
from base.tests.mfa_helpers import add_totp
from base.tests.u5c3a_helpers import ADOPT, PREVIEW, post
from discovery import guided, visibility
from discovery.models import Relation, Resource
from fleet.operations.models import Operation, OperationTarget
from fleet.tests.agents_helpers import make_host

from .discovery_adoption_helpers import Ctx, res
from .u5c3a_helpers import counts, ids

pytestmark = pytest.mark.django_db
RELATED = "/api/v1/models/discovery.resource/actions/adoption-related"


@pytest.fixture
def c() -> Ctx:
    return Ctx()


def by_name(plan: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["name"]: row for row in plan["affected"]}


def second_environment(c: Ctx) -> Environment:
    """Another stage of client A's project."""
    return Environment.objects.create(
        project=c.env_a.project, client=c.a, name="e-a-2", kind="development"
    )


# --- the preview ---------------------------------------------------------------------------


def test_the_preview_of_one_environment_is_own_and_saves_nothing(c: Ctx):
    before = counts()
    response = post(
        c.admin_api,
        PREVIEW,
        resources=ids(*("acme_main", "acme_staging", "beta_prod")),
        environment=c.env_a.pk,
    )
    assert response.status_code == 200, response.content
    plan = response.json()
    assert plan["environment"] == {
        "id": c.env_a.pk, "name": "e-a", "project": c.env_a.project_id,
        "project_name": "p-a", "stage": "staging", "created": False,
    }  # fmt: skip
    rows = by_name(plan)
    # the PostgreSQL server also holds databases nobody assigned yet, so it is not known to be own
    assert rows["odoo19.service"]["isolation"] == "own"
    (server,) = (r for r in rows.values() if r["kind"] == "postgres_server")
    assert server["isolation_label"] == "Not known yet"
    assert (plan["needs_separation"], plan["blocked"], plan["adopted"]) == (False, None, [])
    assert counts() == before


def test_an_item_that_is_adopted_already_is_refused_by_the_preview_too(c: Ctx):
    c.adopt_f2()
    before = counts()
    response = post(c.admin_api, PREVIEW, resources=ids("beta_prod"), environment=c.env_b.pk)
    assert response.status_code == 409
    assert counts() == before


def cross_project(c: Ctx) -> dict[str, Any]:
    for name in ("acme_main", "acme_staging"):
        c.post(c.admin_api, res("database", name), "accept", {"environment": c.env_a.pk})
    response = post(c.admin_api, PREVIEW, resources=ids("beta_prod"), environment=c.env_b.pk)
    assert response.status_code == 200, response.content
    plan: dict[str, Any] = response.json()
    return plan


def test_the_cross_project_preview_shows_needs_separation_and_both_environments(c: Ctx):
    before = counts()
    plan = cross_project(c)
    rows = by_name(plan)
    assert plan["needs_separation"] is True
    assert {r["isolation_label"] for r in rows.values()} == {"Needs separation"}
    runtime = rows["odoo19.service"]
    assert sorted(m["name"] for m in runtime["members"]) == ["p-a / e-a", "p-b / e-b"]
    assert counts() != before  # the two real adoptions above, nothing from the preview itself
    after = counts()
    cross_project_again = post(
        c.admin_api, PREVIEW, resources=ids("beta_prod"), environment=c.env_b.pk
    )
    assert cross_project_again.status_code == 200
    assert counts() == after


def test_the_same_project_on_one_host_is_not_approved(c: Ctx):
    second = second_environment(c)
    last = res("database", "beta_prod")
    server = Relation.objects.get(kind="on_server", source=last).target
    for database in Resource.objects.filter(
        relations_out__kind="on_server", relations_out__target=server
    ).exclude(pk=last.pk):  # every other database on the server has its environment
        c.post(c.admin_api, database, "accept", {"environment": c.env_a.pk})
    plan = post(c.admin_api, PREVIEW, resources=[last.pk], environment=second.pk).json()
    rows = by_name(plan)
    assert rows[server.name]["isolation_label"] == "Same project and host, not approved"
    assert rows["odoo19.service"]["isolation_label"] == "Needs separation"
    assert plan["needs_separation"] is True


def test_a_new_project_and_environment_are_previewed_and_not_created(c: Ctx):
    before = counts()
    spec = {"project": {"name": "Gamma ERP", "client": c.a.pk}, "stage": "production"}
    response = post(c.admin_api, PREVIEW, resources=ids("acme_main"), environment=spec)
    assert response.status_code == 200, response.content
    plan = response.json()
    assert plan["environment"]["created"] is True
    assert (plan["environment"]["project_name"], plan["environment"]["name"]) == (
        "Gamma ERP", "Production",
    )  # fmt: skip
    assert counts() == before
    assert not Project.objects.filter(name="Gamma ERP").exists()


def test_errors_are_named_after_the_dialogs_fields(c: Ctx):
    spec = {"project": {"name": "", "client": c.a.pk}, "stage": "production"}
    response = post(c.admin_api, PREVIEW, resources=ids("acme_main"), environment=spec)
    assert response.status_code == 400
    assert "project_name" in response.json()
    response = post(
        c.admin_api,
        PREVIEW,
        resources=ids("acme_main"),
        environment={"project": c.env_a.project_id, "stage": "moon"},
    )
    assert response.status_code == 400 and "stage" in response.json()
    response = post(c.admin_api, PREVIEW, resources=ids("acme_main"), environment=999_999)
    assert response.status_code == 400 and "environment" in response.json()
    response = post(c.admin_api, PREVIEW, resources=[], environment=c.env_a.pk)
    assert response.status_code == 400 and "resources" in response.json()


def test_a_selection_without_a_database_takes_no_environment(c: Ctx):
    runtime = res("runtime", "odoo19.service").pk
    assert (
        post(c.admin_api, PREVIEW, resources=[runtime], environment=c.env_a.pk).status_code == 400
    )
    assert post(c.admin_api, PREVIEW, resources=[runtime]).json()["environment"] is None


# --- the scoped adopter ----------------------------------------------------------------------


def trim_world(c: Ctx) -> tuple[Any, str]:
    """Client B's database is adopted already; client A's adopter previews one of their own on the
    same Odoo service. The name that must never reach them is client B's environment."""
    c.post(c.admin_api, res("database", "beta_prod"), "accept", {"environment": c.env_b.pk})
    return api_as(c.adopter("trim-adopter", c.a)), "p-b / e-b"


def test_the_preview_names_only_the_environments_the_adopter_may_see(c: Ctx):
    api, foreign = trim_world(c)
    before = counts()
    response = post(api, PREVIEW, resources=ids("acme_main"), environment=c.env_a.pk)
    assert response.status_code == 200, response.content
    assert foreign not in response.content.decode()
    runtime = by_name(response.json())["odoo19.service"]
    assert [m["name"] for m in runtime["members"]] == ["p-a / e-a"]
    assert runtime["isolation_label"] == "Needs separation"  # the state itself is not secret
    assert counts() == before


def test_mutation_without_the_trim_the_preview_leaks_the_other_client(c: Ctx, monkeypatch):
    """Take the trim away and the foreign environment shows: the check above does bite."""
    api, foreign = trim_world(c)
    monkeypatch.setattr(visibility, "derived_for", lambda ctx, resource: resource.derived)
    response = post(api, PREVIEW, resources=ids("acme_main"), environment=c.env_a.pk)
    assert foreign in response.content.decode()


def test_an_adopter_cannot_use_an_environment_of_another_client(c: Ctx):
    api = api_as(c.adopter("scope-adopter", c.a))
    before = counts()
    for url in (PREVIEW, ADOPT):
        response = post(api, url, resources=ids("acme_main"), environment=c.env_b.pk)
        assert response.status_code == 400 and "environment" in response.json()
    assert counts() == before


def test_an_adopter_cannot_create_projects_or_environments(c: Ctx):
    api = api_as(c.adopter("create-adopter", c.a))
    adds = RoleCapability.objects.filter(role__key="developer", capability="add_clients")
    adds.update(level="none")
    spec = {"project": {"name": "Sneaky", "client": c.a.pk}, "stage": "staging"}
    before = counts()
    for url in (PREVIEW, ADOPT):
        assert post(api, url, resources=ids("acme_main"), environment=spec).status_code == 403
    assert counts() == before


def test_an_adopter_who_may_add_projects_gets_one_with_its_first_environment(c: Ctx):
    api = api_as(c.adopter("add-adopter", c.a))  # a developer adds projects by default
    elsewhere = {"project": {"name": "Theirs", "client": c.b.pk}, "stage": "staging"}
    assert post(api, ADOPT, resources=ids("acme_main"), environment=elsewhere).status_code == 400
    spec = {"project": {"name": "Own", "client": c.a.pk}, "stage": "staging"}
    assert post(api, PREVIEW, resources=ids("acme_main"), environment=spec).status_code == 200
    assert not Project.objects.filter(name="Own").exists()
    assert post(api, ADOPT, resources=ids("acme_main"), environment=spec).status_code == 200
    [environment] = Environment.objects.filter(project__name="Own")
    assert (environment.client_id, environment.kind) == (c.a.pk, "staging")
    # an environment in a project that exists is not part of that right
    more = {"project": environment.project_id, "stage": "production"}
    response = post(api, ADOPT, resources=ids("acme_staging"), environment=more)
    assert response.status_code == 403


# --- adopting several, all or nothing ----------------------------------------------------------


def test_adopting_creates_the_project_and_environment_and_adopts_everything(c: Ctx):
    spec = {
        "project": {"name": "Gamma ERP", "client": c.a.pk},
        "stage": "production",
        "name": "Live",
    }
    runtime = res("runtime", "odoo19.service").pk
    response = post(
        c.admin_api,
        ADOPT,
        resources=[*ids("acme_main", "acme_staging", "beta_prod"), runtime],
        environment=spec,
    )
    assert response.status_code == 200, response.content
    plan = response.json()
    environment = Environment.objects.get(pk=plan["environment"]["id"])
    assert (environment.project.name, environment.name, environment.kind) == (
        "Gamma ERP",
        "Live",
        "production",
    )
    assert set(Resource.objects.filter(pk__in=plan["adopted"]).values_list("state", flat=True)) == {
        "adopted"
    }
    assert {
        res("database", n).environment_id for n in ("acme_main", "acme_staging", "beta_prod")
    } == {environment.pk}
    assert plan["needs_separation"] is False


def failing_batch(c: Ctx) -> tuple[list[int], dict[str, Any]]:
    """Two databases and a third that is adopted already: the third refuses the whole batch."""
    c.post(c.admin_api, res("database", "beta_prod"), "accept", {"environment": c.env_b.pk})
    return ids("acme_main", "acme_staging", "beta_prod"), counts()


def test_one_failing_resource_leaves_none_adopted(c: Ctx):
    batch, before = failing_batch(c)
    before = counts()
    spec = {"project": {"name": "Gamma ERP", "client": c.a.pk}, "stage": "production"}
    response = post(c.admin_api, ADOPT, resources=batch, environment=spec)
    assert response.status_code == 409, response.content
    assert counts() == before  # no project, no environment, no adopted database, no audit event


def test_a_failing_host_level_resource_stops_an_adopters_whole_batch(c: Ctx):
    api = api_as(c.adopter("batch-adopter", c.a))
    before = counts()
    runtime = res("runtime", "odoo19.service").pk
    response = post(api, ADOPT, resources=[*ids("acme_main"), runtime], environment=c.env_a.pk)
    assert response.status_code == 403
    assert counts() == before


def test_a_layout_that_needs_separation_is_adopted_only_when_acknowledged(c: Ctx):
    c.post(c.admin_api, res("database", "beta_prod"), "accept", {"environment": c.env_b.pk})
    before = counts()
    body = {"resources": ids("acme_main"), "environment": c.env_a.pk}
    refused = post(c.admin_api, ADOPT, **body)
    assert refused.status_code == 400 and "acknowledge" in refused.json()
    assert counts() == before
    accepted = post(c.admin_api, ADOPT, **body, acknowledge=True)
    assert accepted.status_code == 200 and accepted.json()["needs_separation"] is True
    assert res("database", "acme_main").state == "adopted"


def test_servers_that_would_share_a_service_are_adopted_one_at_a_time(c: Ctx):
    other = Resource.objects.get(pk=res("database", "acme_staging").pk)
    other.host = make_host("elsewhere")  # the Odoo service still serves it
    other.save()
    c.post(c.admin_api, res("database", "beta_prod"), "accept", {"environment": c.env_b.pk})
    batch = ids("acme_main", "acme_staging")
    plan = post(c.admin_api, PREVIEW, resources=batch, environment=c.env_a.pk).json()
    assert plan["needs_separation"] and plan["blocked"] == guided.MIXED
    response = post(c.admin_api, ADOPT, resources=batch, environment=c.env_a.pk, acknowledge=True)
    assert response.status_code == 409
    assert Resource.objects.filter(pk__in=batch, state="adopted").count() == 0


# --- related items and permissions -------------------------------------------------------------


def test_a_runtime_brings_its_databases_and_their_filestore(c: Ctx):
    runtime = res("runtime", "odoo19.service").pk
    found = c.admin_api.get(RELATED, {"resources": str(runtime)}).json()
    kinds = {row["kind"] for row in found}
    assert "database" in kinds
    assert {row["name"] for row in found if row["kind"] == "database"} >= {
        "acme_main",
        "acme_staging",
        "beta_prod",
    }
    assert all(row["note"] for row in found)
    assert c.admin_api.get(RELATED).json() == []


def test_forged_requests_are_refused_without_the_capability(c: Ctx):
    nobody = api_as(make_user("no-adopt"))
    developer = User.objects.create(username="dev-no-adopt")
    Grant.objects.create(user=developer, role=Role.objects.get(key="developer"), client=c.a)
    before = counts()
    for api in (nobody, api_as(developer)):
        for url in (PREVIEW, ADOPT):
            assert (
                post(api, url, resources=ids("acme_main"), environment=c.env_a.pk).status_code
                == 403
            )
        assert api.get(RELATED, {"resources": str(ids("acme_main")[0])}).status_code == 403
    # each refusal of a signed-in role leaves one denial row (the engine's), and nothing else
    assert AuditEvent.objects.filter(action="api.denied").count() == 6
    anonymous = APIClient()
    for url in (PREVIEW, ADOPT):
        assert post(anonymous, url, resources=ids("acme_main")).status_code in (401, 403)
    assert counts() == {**before, "audit": before["audit"] + 6}


def test_a_consultant_cannot_adopt(c: Ctx):
    user = User.objects.create(username="consultant-adopt")
    Grant.objects.create(
        user=user, role=Role.objects.get(key="functional_consultant"), environment=c.env_a
    )
    api = api_as(user)
    assert post(api, ADOPT, resources=ids("acme_main"), environment=c.env_a.pk).status_code == 403


# --- links to resources ---------------------------------------------------------------------


def test_a_resource_address_redirects_to_its_server_workspace(c: Ctx, client):
    runtime = res("runtime", "odoo19.service")
    client.force_login(c.admin)
    response = client.get(f"/resources/{runtime.pk}")
    assert response.status_code == 302
    assert response["Location"] == f"/hosts/{runtime.host_id}?view=workspace&child={runtime.pk}"
    assert client.get(f"/resources/{runtime.pk}", follow=False).status_code == 302
    shell = client.get("/resources/2000000000")
    assert shell.status_code == 200 and b'id="start-data"' in shell.content  # not-found in the app


def test_a_resource_outside_the_callers_scope_does_not_redirect(c: Ctx, client):
    c.post(c.admin_api, res("database", "beta_prod"), "accept", {"environment": c.env_b.pk})
    outsider = c.adopter("redirect-adopter", c.a)
    client.force_login(outsider)
    database = res("database", "beta_prod")
    assert client.get(f"/resources/{database.pk}").status_code == 200  # the application's not-found


def test_the_resource_list_is_gone_but_search_still_finds_resources(c: Ctx):
    hits = c.admin_api.get("/api/v1/search", {"q": "acme_main"}).json()["results"]
    found = [h for h in hits if h["kind"] == "resource"]
    assert found and found[0]["route"] == f"/resources/{found[0]['id']}"
    nav = c.admin_api.get("/api/v1/navigation?version=2").json()
    keys = {item["key"] for group in nav["apps"] for item in group["items"]}
    assert (
        "resources" not in keys
        and {"fleet.agents_host_menu", "discovery.discovery_candidate_menu"} <= keys
    )
    assert not any(group["key"] == "more" for group in nav["apps"])


# --- Discovery ------------------------------------------------------------------------------


def test_discovery_lists_found_items_across_servers_and_nothing_else(c: Ctx):
    c.adopt_f2()
    listed = c.admin_api.get(
        "/api/v1/models/discovery.candidate/?page_size=100&ordering=problem"
    ).json()["results"]
    assert listed and {row["state"] for row in listed} == {"candidate"}
    assert "acme_main" not in {row["name"] for row in listed}
    by_host = c.admin_api.get(
        f"/api/v1/models/discovery.candidate/?host={c.host.pk}&kind=filestore"
    ).json()["results"]
    assert {row["kind"] for row in by_host} <= {"filestore"}
    groups = c.admin_api.get("/api/v1/models/discovery.candidate/?group_by=kind").json()
    assert groups["count"] >= 1
    assert all("looks_like" in row for row in listed)


def test_discovery_is_for_whoever_may_review_scans_only(c: Ctx):
    developer = User.objects.create(username="dev-discovery")
    Grant.objects.create(user=developer, role=Role.objects.get(key="developer"), client=c.a)
    assert api_as(developer).get("/api/v1/models/discovery.candidate/").status_code == 403
    assert api_as(developer).get("/api/v1/views/discovery.Candidate").status_code == 404


def test_problems_come_first(c: Ctx):
    for name, env in (("acme_main", c.env_a), ("beta_prod", c.env_b)):
        c.post(c.admin_api, res("database", name), "accept", {"environment": env.pk})
    listed = c.admin_api.get(
        "/api/v1/models/discovery.candidate/?page_size=100&ordering=problem"
    ).json()["results"]
    assert (
        listed[0]["name"] == "odoo19.service" and listed[0]["isolation_label"] == "Needs separation"
    )
    assert listed[0]["looks_like"].endswith("databases")


def test_the_consultant_sees_no_foreign_names_in_the_preview(c: Ctx):
    from base.accounts.models import RoleCapability

    c.post(c.admin_api, res("database", "beta_prod"), "accept", {"environment": c.env_b.pk})
    for capability, level in (("adopt_inventory", "assigned"), ("discover_hosts", "all")):
        RoleCapability.objects.filter(
            role__key="functional_consultant", capability=capability
        ).update(level=level)
    user = User.objects.create(username="u5c3a-consultant")
    add_totp(user)
    Grant.objects.create(user=user, role=Role.objects.get(key="functional_consultant"), client=c.a)
    response = post(api_as(user), PREVIEW, resources=ids("acme_main"), environment=c.env_a.pk)
    assert response.status_code == 200, response.content
    body = response.content.decode()
    assert "e-b" not in body and "p-b" not in body and "beta" not in body.lower()


# --- what the browser is told -----------------------------------------------------------------


def test_the_engine_declares_the_bulk_action_the_link_and_the_way_in(c: Ctx):
    hosts = c.admin_api.get("/api/v1/views/agents.Host").json()
    assert hosts["workspace"]["more_action"] == "found"
    assert hosts["workspace"]["more_after"] == 8
    assert [a["key"] for a in hosts["actions"]] == ["found"]
    assert hosts["actions"][0]["parameters"] == {"host": "$id"}
    found = c.admin_api.get("/api/v1/views/discovery.Candidate").json()
    assert found["list"]["bulk"] == {"key": "adopt", "label": "Adopt…"}
    assert found["workspace_parent"]["route"] == "/hosts"  # a found item opens in its server
    assert [g["key"] for g in found["list"]["group_by"]] == ["host", "kind"]


def test_a_servers_discovery_scan_is_found_among_its_operations(c: Ctx):
    operation = Operation.objects.create(
        principal=c.admin, action_type="host.discover", action_version=1,
        idempotency_key="u5c3a", request_hash="x", targets=[], state="running",
    )  # fmt: skip
    OperationTarget.objects.create(operation=operation, target_host=c.host)
    query = "action_type=host.discover&ordering=-created_at&page_size=1"
    rows = c.admin_api.get(f"/api/v1/models/operations.operation/?host={c.host.pk}&{query}").json()[
        "results"
    ]
    assert [row["status"] for row in rows] == ["Running"]
    other = make_host("other")
    assert (
        c.admin_api.get(f"/api/v1/models/operations.operation/?host={other.pk}&{query}").json()[
            "results"
        ]
        == []
    )
