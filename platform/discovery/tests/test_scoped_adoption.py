"""Scoped adoption (decision 0176 Q2): a role with "Adopt databases" at `assigned`
and no "Run scans"
reads the found items it may adopt, narrowed by the record rule, and never another client's scans.
A permission that has been granted does something in the browser."""

import pytest

from base.accounts.models import Grant, Role, RoleCapability
from base.tests.invitations_grants_helpers import api_as, make_user
from fleet.tests.agents_helpers import make_host

from .discovery_adoption_helpers import Ctx, res, scan
from .discovery_adoption_helpers import c as c

pytestmark = pytest.mark.django_db
CANDIDATES = "/api/v1/models/discovery.candidate/"


def adopter(c: Ctx):
    """A client-A adopter whose environment already uses the debian server (Q3 b: acme_staging
    is adopted into it first), so the other found databases on that server are theirs to see."""
    adopted = c.post(
        c.admin_api, res("database", "acme_staging"), "accept", {"environment": c.env_a.pk}
    )
    assert adopted.status_code == 200, adopted.content
    RoleCapability.objects.filter(role__key="developer", capability="adopt_inventory").update(
        level="assigned"
    )
    RoleCapability.objects.filter(role__key="developer", capability="discover_hosts").update(
        level="none"
    )
    user = make_user("scoped")
    Grant.objects.create(user=user, role=Role.objects.get(key="developer"), client=c.a)
    return api_as(user)


def listed(api) -> set[str]:
    response = api.get(CANDIDATES + "?page_size=100")
    assert response.status_code == 200, response.content
    return {row["name"] for row in response.json()["results"]}


def test_the_adopter_reads_the_found_databases_it_may_adopt(c: Ctx):
    assert "acme_main" in listed(adopter(c))


def test_the_adopter_sees_unlinked_databases_only_on_servers_its_environments_use(c: Ctx):
    api = adopter(c)
    elsewhere = scan(make_host("elsewhere"))  # no environment of client A uses this server
    far = elsewhere.host.resources.get(kind="database", name="acme_main")
    near = c.scan_row.host.resources.get(kind="database", name="acme_main")
    shown = api.get(CANDIDATES + "?page_size=100").json()["results"]
    assert near.pk in {row["id"] for row in shown}
    assert far.pk not in {row["id"] for row in shown}
    one = f"/api/v1/models/discovery.resource/{far.pk}"
    assert api.get(one).status_code == 404
    assert c.post(api, far, "accept", {"environment": c.env_a.pk}).status_code == 404


def test_the_adopter_sees_nothing_of_another_clients_items(c: Ctx):
    api = adopter(c)
    adopted = c.post(
        c.admin_api, res("database", "beta_prod"), "accept", {"environment": c.env_b.pk}
    )
    assert adopted.status_code == 200, adopted.content  # beta_prod now belongs to client B
    assert "beta_prod" not in listed(api)
    other = res("database", "beta_prod")
    assert api.get(f"/api/v1/models/discovery.resource/{other.pk}").status_code == 404


def test_the_adopter_can_adopt_a_found_database_into_its_own_environment(c: Ctx):
    api = adopter(c)
    response = c.post(api, res("database", "acme_main"), "accept", {"environment": c.env_a.pk})
    assert response.status_code == 200, response.content


def test_the_adopter_cannot_adopt_into_another_clients_environment(c: Ctx):
    api = adopter(c)
    response = c.post(api, res("database", "acme_main"), "accept", {"environment": c.env_b.pk})
    assert response.status_code in (400, 404), response.content


def test_the_adopter_does_not_see_scans_without_run_scans(c: Ctx):
    api = adopter(c)
    assert api.get("/api/v1/models/discovery.scan/").status_code == 403
    assert api.get(f"/api/v1/models/discovery.scan/{c.scan_row.pk}").status_code == 403


def test_a_person_with_no_adopt_permission_still_cannot_read_found_items(c: Ctx):
    user = make_user("plain")
    Grant.objects.create(user=user, role=Role.objects.get(key="developer"), client=c.a)
    assert api_as(user).get(CANDIDATES).status_code == 403
