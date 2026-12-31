"""U5c3b: separation in Attention, the Operations tab's filters, "Add existing environment" from a
project and the found-database search it uses (decision 0128)."""

from typing import Any

import pytest

from base.accounts.models import Grant, Role, RoleCapability
from base.tenancy.models import Environment
from base.tests.invitations_grants_helpers import api_as, make_user
from base.tests.u5c3a_helpers import ADOPT, PREVIEW, post
from discovery import visibility
from discovery.models import Resource
from fleet.operations.models import Operation, OperationTarget
from fleet.tests.agents_helpers import make_host

from .discovery_adoption_helpers import Ctx, res
from .u5c3a_helpers import counts, ids

pytestmark = pytest.mark.django_db
ATTENTION = "/api/v1/attention?ordering=urgency&page_size=100"


@pytest.fixture
def c() -> Ctx:
    return Ctx()


def separation(api: Any) -> list[dict[str, Any]]:
    rows = api.get(ATTENTION).json()["results"]
    return [row for row in rows if row["kind"] in ("needs_separation", "same_project_not_approved")]


def shared_world(c: Ctx) -> None:
    """Both clients' databases on one Odoo service (and one PostgreSQL server)."""
    c.adopt_f2()


# --- separation in Attention -------------------------------------------------------------------


def test_a_shared_service_is_an_attention_item_that_opens_its_server_workspace(c: Ctx):
    shared_world(c)
    runtime = res("runtime", "odoo19.service")
    assert runtime.derived["isolation"] == "needs_separation"
    items = separation(c.admin_api)
    mine = [row for row in items if row["id"] == str(runtime.pk)]
    assert len(mine) == 1 and mine[0]["kind"] == "needs_separation"
    assert mine[0]["route"] == f"/hosts/{c.host.pk}?view=workspace&child={runtime.pk}"
    # the shared resource and every environment sharing it are named to an administrator
    assert "odoo19.service" in mine[0]["label"]
    assert "p-a / e-a" in mine[0]["label"] and "p-b / e-b" in mine[0]["label"]
    # and they count in the top bar's number
    assert c.admin_api.get("/api/v1/attention?page_size=1").json()["count"] >= len(items)


def test_a_scoped_person_sees_only_their_own_environments_in_the_item(c: Ctx, monkeypatch):
    shared_world(c)
    adopter = c.adopter("attention-adopter", c.a)
    api = api_as(adopter)
    items = separation(api)
    assert items, "the shared service is theirs to know about"
    body = str(items)
    assert "p-a / e-a" in body
    assert "p-b" not in body and "e-b" not in body and "beta" not in body.lower()
    assert "shared with other environments" in body
    # mutation proof: without the trim by `members_for` the other client's environment shows
    everyone = lambda ctx, resource: resource.derived["members"]  # noqa: E731
    monkeypatch.setattr(visibility, "members_for", everyone)
    assert "p-b / e-b" in str(separation(api_as(adopter)))


def test_the_item_is_gone_when_the_layout_is_separated(c: Ctx):
    shared_world(c)
    assert separation(c.admin_api)
    # client B's database moves into client A's environment: one environment left on the service
    response = c.post(
        c.admin_api, res("database", "beta_prod"), "edit", {"environment": c.env_a.pk}
    )
    assert response.status_code == 200, response.content
    assert res("runtime", "odoo19.service").derived["isolation"] == "own"
    assert [row for row in separation(c.admin_api) if "odoo19" in row["label"]] == []


def test_a_same_project_server_is_a_warning_item(c: Ctx):
    """Two stages of one project on one PostgreSQL server: approvable, not approved yet."""
    from .u5c1_isolation_helpers import pg_two_environments

    pg_two_environments(c.a)
    kinds = {row["kind"] for row in separation(c.admin_api)}
    assert "same_project_not_approved" in kinds


# --- the Operations tab -----------------------------------------------------------------------


def operation_on(c: Ctx, host: Any, key: str) -> Operation:
    operation = Operation.objects.create(
        principal=c.admin, action_type="host.discover", action_version=1,
        idempotency_key=key, request_hash=key, targets=[], state="running",
    )  # fmt: skip
    OperationTarget.objects.create(operation=operation, target_host=host)
    return operation


def test_a_servers_operation_tab_lists_only_its_own_operations(c: Ctx):
    other = make_host("other-host")
    mine, theirs = operation_on(c, c.host, "tab-mine"), operation_on(c, other, "tab-theirs")
    rows = c.admin_api.get(
        f"/api/v1/models/operations.operation/?host={c.host.pk}&page_size=5"
    ).json()["results"]
    assert [row["id"] for row in rows] == [str(mine.pk)]
    assert str(theirs.pk) not in str(rows)
    # a scoped developer is shown the same list, trimmed, and never the other server's operation
    api = api_as(c.adopter("tab-dev", c.a))
    scoped = api.get(f"/api/v1/models/operations.operation/?host={c.host.pk}").json()["results"]
    assert str(theirs.pk) not in str(scoped)
    assert {row["id"] for row in scoped} <= {row["id"] for row in rows}


def test_the_tab_is_declared_on_the_environment_and_server_forms_and_the_smart_button_is_gone(
    c: Ctx,
):
    def tabs(model: str) -> list[dict[str, Any]]:
        form = c.admin_api.get(f"/api/v1/views/{model}").json()["form"]
        return [n for n in form["children"] if n["type"] == "tab"]

    def types(model: str) -> list[str]:
        form = c.admin_api.get(f"/api/v1/views/{model}").json()["form"]
        return [n["type"] for n in form["children"]]

    for model, target in (("tenancy.Environment", "environment"), ("agents.Host", "host")):
        operations = [t for t in tabs(model) if t["key"] == "operations"]
        assert len(operations) == 1
        (field,) = operations[0]["children"]
        assert (field["widget"], field["target_filter"], field["route"]) == (
            "related_records", target, "/operations",
        )  # fmt: skip
    assert "smartbutton" not in types("tenancy.Environment")


# --- Add existing environment ------------------------------------------------------------------


def project_action(api: Any) -> dict[str, Any] | None:
    form = api.get("/api/v1/views/tenancy.Project").json()["form"]
    header: dict[str, Any] = next(
        (n for n in form["children"] if n["type"] == "header"), {"children": []}
    )
    return next((n for n in header["children"] if n.get("action") == "project.adopt"), None)


def test_the_project_offers_the_action_only_to_whoever_may_adopt(c: Ctx):
    plain = make_user("plain-consultant")  # a role that may not adopt
    Grant.objects.create(user=plain, role=Role.objects.get(key="functional_consultant"), client=c.a)
    RoleCapability.objects.filter(
        role__key="functional_consultant", capability="adopt_inventory"
    ).update(level="none")
    adopter = c.adopter("project-adopter", c.a)
    assert project_action(c.admin_api) is not None
    assert project_action(api_as(adopter)) is not None
    assert project_action(api_as(plain)) is None


def test_found_databases_are_searched_by_name_and_by_server(c: Ctx):
    rows = c.admin_api.get(
        "/api/v1/models/discovery.candidate/?kind=database&search=acme_main"
    ).json()["results"]
    assert [row["name"] for row in rows] == ["acme_main"]
    by_server = c.admin_api.get(
        "/api/v1/models/discovery.candidate/?kind=database&search=debian"
    ).json()
    assert {row["name"] for row in by_server["results"]} >= {"acme_main", "beta_prod"}
    assert (
        c.admin_api.get("/api/v1/models/discovery.candidate/?kind=database&search=nowhere").json()[
            "count"
        ]
        == 0
    )


def test_a_project_the_person_cannot_see_is_refused_even_when_forged(c: Ctx):
    api = api_as(c.adopter("forger", c.a))
    before = counts()
    foreign = c.env_b.project_id
    for url in (PREVIEW, ADOPT):
        spec = {"project": foreign, "stage": "staging", "name": "Forged"}
        response = post(api, url, resources=ids("acme_main"), environment=spec)
        assert response.status_code in (400, 403), response.content
    # a project that does not exist is refused the same way
    spec = {"project": 999_999, "stage": "staging"}
    response = post(api, PREVIEW, resources=ids("acme_main"), environment=spec)
    assert response.status_code in (400, 403)
    assert counts() == before
    assert not Environment.objects.filter(name="Forged").exists()
    assert Resource.objects.get(name="acme_main").state == "candidate"
