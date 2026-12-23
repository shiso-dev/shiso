"""U5c1: V1P10 on the server (decisions 0113 and 0116). Built straight on the models: a scan, the
resources and the relations a scan would have found, then `derive`, the adoption API and the
`rederive_resources` command. Nothing here approves a PostgreSQL arrangement (that is M06)."""

from io import StringIO
from typing import Any

import pytest
from django.core.management import call_command
from django.utils import timezone

from base.accounts.models import Grant, Role, RoleCapability
from base.tenancy.models import Client, Environment
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.tests.u5c1_isolation_helpers import acme as acme
from base.tests.u5c1_isolation_helpers import env, project
from discovery.capabilities import capabilities
from discovery.derive import derive
from discovery.models import Relation, Resource

from .u5c1_isolation_helpers import K, Site, pg_two_environments

pytestmark = pytest.mark.django_db


def fresh(r: Resource) -> dict[str, Any]:
    r.refresh_from_db()
    derived: dict[str, Any] = r.derived
    return derived


def member(e: Environment) -> dict[str, int]:
    return {"environment": e.pk, "project": e.project_id, "client": e.client_id}


# --- 1-3. Odoo runtime ---------------------------------------------------------------------


def test_1_a_runtime_with_one_environment_and_one_unassigned_database_is_unknown(acme: Client):
    site, e = Site(), env(project(acme, "erp"), "prod")
    rt = site.runtime("odoo", site.database("a", e), site.database("b", None))
    derive(site.scan, [rt])
    d = fresh(rt)
    assert d["isolation"] == "unknown" and d["shared"] == "unknown"
    assert d["members"] == [member(e)]


def test_2_a_runtime_with_two_environments_and_an_unassigned_database_needs_separation(
    acme: Client,
):
    site, erp = Site(), project(acme, "erp")
    e1, e2 = env(erp, "prod"), env(erp, "stage")
    dbs = [site.database("a", e1), site.database("b", e2), site.database("c", None)]
    rt = site.runtime("odoo", *dbs)
    derive(site.scan, [rt])
    d = fresh(rt)
    assert d["isolation"] == "needs_separation" and d["shared"] is True
    assert d["members"] == [member(e1), member(e2)]
    assert [x["environment"] for x in d["scope"]] == [e1.pk, e2.pk, None]  # existing keys stay


def test_3_production_and_staging_of_one_project_on_one_service_need_separation(acme: Client):
    site, erp = Site(), project(acme, "erp")
    prod, stage = env(erp, "prod", "production"), env(erp, "stage")
    rt = site.runtime("odoo", site.database("p", prod), site.database("s", stage))
    derive(site.scan, [rt])
    d = fresh(rt)
    assert d["isolation"] == "needs_separation" and d["shared"] is True
    assert d["clients"] == [acme.pk]  # one client: the old per-client rule called this not shared


def test_a_runtime_with_one_assigned_environment_is_its_own_and_an_empty_one_unknown(acme: Client):
    site, e = Site(), env(project(acme, "erp"), "prod")
    own = site.runtime("own", site.database("a", e), site.database("b", e))
    empty = site.runtime("empty")
    derive(site.scan, [own, empty])
    assert (fresh(own)["isolation"], fresh(own)["shared"]) == ("own", False)
    assert (fresh(empty)["isolation"], fresh(empty)["shared"]) == ("unknown", "unknown")


# --- 4-6. PostgreSQL server ----------------------------------------------------------------


def test_4_one_project_two_environments_every_runtime_on_the_host_is_not_approved(acme: Client):
    _, server, (e1, e2) = pg_two_environments(acme)
    d = fresh(server)
    assert d["isolation"] == "same_project_not_approved" and d["shared"] is True
    assert d["members"] == [member(e1), member(e2)] and d["shared_by"] == ["odoo-1", "odoo-2"]


def test_5_a_member_runtime_on_another_host_needs_separation(acme: Client):
    _, server, _ = pg_two_environments(acme, other_host=True)
    assert fresh(server)["isolation"] == "needs_separation"


def test_6_a_server_shared_by_two_projects_needs_separation(acme: Client):
    _, server, _ = pg_two_environments(acme, same_project=False)
    assert fresh(server)["isolation"] == "needs_separation"


def test_a_server_with_one_environment_is_its_own_and_nothing_or_a_loose_database_is_unknown(
    acme: Client,
):
    site, e = Site(), env(project(acme, "erp"), "prod")
    server, empty = site.add(K.POSTGRES_SERVER, "pg:5432"), site.add(K.POSTGRES_SERVER, "e:5432")
    site.database("a", e, server)
    derive(site.scan, [server, empty])
    assert (fresh(server)["isolation"], fresh(server)["shared"]) == ("own", False)
    assert (fresh(empty)["isolation"], fresh(empty)["shared"]) == ("unknown", "unknown")
    site.database("b", None, server)
    derive(site.scan, [server])
    assert (fresh(server)["isolation"], fresh(server)["shared"]) == ("unknown", "unknown")


def test_an_unassigned_database_turns_an_approvable_group_into_needs_separation(acme: Client):
    site, server, _ = pg_two_environments(acme)
    site.database("loose", None, server)
    derive(site.scan, [server])
    assert fresh(server)["isolation"] == "needs_separation"


# --- 7. re-derivation on assign, move and release ------------------------------------------


def test_7_assigning_moving_or_releasing_a_database_re_derives_the_server_too(acme: Client):
    erp, shop = project(acme, "erp"), project(acme, "shop")
    e1, e2, other = env(erp, "prod"), env(erp, "stage"), env(shop, "prod")
    site = Site()
    server = site.add(K.POSTGRES_SERVER, "pg:5432")
    d1, d2 = (site.database(n, None, server, "candidate") for n in ("d1", "d2"))
    derive(site.scan, [server])
    api = api_as(make_admin("boss"))

    def act(db: Resource, verb: str, environment: Environment | None = None) -> str:
        body = {"environment": environment.pk} if environment else {}
        response = api.post(
            f"/api/v1/models/discovery.resource/{db.pk}/actions/{verb}", body, format="json"
        )
        assert response.status_code == 200, response.content
        return str(fresh(server)["isolation"])

    assert act(d1, "accept", e1) == "unknown"  # one environment, one database still unassigned
    assert act(d2, "accept", e2) == "same_project_not_approved"
    assert act(d2, "edit", other) == "needs_separation"  # moved to another project
    assert act(d2, "edit", e2) == "same_project_not_approved"
    assert act(d2, "unadopt") == "unknown"  # released: one member and an unassigned database
    assert [m["environment"] for m in fresh(server)["members"]] == [e1.pk]


def test_assigning_a_database_re_derives_the_server_its_runtime_uses(acme: Client):
    site, e = Site(), env(project(acme, "erp"), "prod")
    server = site.add(K.POSTGRES_SERVER, "pg:5432")
    db = site.database("d", None, state="candidate")  # not ON_SERVER: its runtime points there
    site.runtime("odoo", db, server=server)
    derive(site.scan, [server])
    assert fresh(server)["isolation"] == "unknown"
    api = api_as(make_admin("boss"))
    api.post(
        f"/api/v1/models/discovery.resource/{db.pk}/actions/accept",
        {"environment": e.pk},
        format="json",
    )
    assert fresh(server)["isolation"] == "own"


# --- 8. the command ------------------------------------------------------------------------


def test_8_the_command_gives_the_same_result_when_it_runs_a_second_time(acme: Client):
    _, server, _ = pg_two_environments(acme)
    Resource.objects.filter(kind__in=[K.RUNTIME, K.POSTGRES_SERVER]).update(derived={})
    out = StringIO()
    call_command("rederive_resources", stdout=out)
    first = dict(Resource.objects.values_list("pk", "derived"))
    assert "3 resources re-derived, 3 changed." in out.getvalue()
    assert first[server.pk]["isolation"] == "same_project_not_approved"
    out = StringIO()
    call_command("rederive_resources", stdout=out)
    assert dict(Resource.objects.values_list("pk", "derived")) == first
    assert "3 resources re-derived, 0 changed." in out.getvalue()


# --- 9. capabilities -----------------------------------------------------------------------


def test_9_restart_and_deploy_say_why_they_wait_and_which_milestone_delivers_the_fix(
    acme: Client,
):
    site, erp = Site(), project(acme, "billing")
    shared = site.runtime(
        "shared", site.database("a", env(erp, "prod")), site.database("b", env(erp, "stage"))
    )
    own = site.runtime("own", site.database("c", env(erp, "dev")))
    Resource.objects.filter(pk=own.pk).update(attributes={"unit": "own.service"})
    local = site.add(Resource.Kind.POSTGRES_SERVER, "pg-local")
    Relation.objects.create(
        kind="uses_server", source=own, target=local, basis="local", last_scan=site.scan
    )
    own.refresh_from_db()
    _, server, _ = pg_two_environments(acme)
    derive(site.scan, [shared, own])
    now = timezone.now()
    for resource, reason, milestone in [
        (shared, "needs a separation plan", "M13"),
        (server, "needs an approved sharing arrangement", "M06"),
    ]:
        caps = capabilities(Resource.objects.get(pk=resource.pk), now)
        for name in ("restart", "deploy"):
            assert (caps[name]["reason"], caps[name]["milestone"]) == (reason, milestone), name
            assert caps[name]["state"] == "unsupported"
        assert (
            caps["observe"]["milestone"] == "M03" and "separation" not in caps["observe"]["reason"]
        )
    caps = capabilities(Resource.objects.get(pk=shared.pk), now)
    assert caps["logs"]["reason"] == "not enabled yet: delivered by M06"  # unchanged
    assert "sleep" not in caps
    own_caps = capabilities(Resource.objects.get(pk=own.pk), now)
    assert own_caps["restart"]["milestone"] == "M06"
    assert own_caps["restart"]["state"] == "enabled"


# --- 10. a scoped developer sees only their own members ------------------------------------


def test_10_a_scoped_developer_sees_only_their_own_members_and_runtimes(acme: Client):
    beta = Client.objects.create(name="Beta", slug="beta")
    mine, theirs = env(project(acme, "erp"), "prod"), env(project(beta, "erp"), "prod")
    site = Site()
    server = site.add(K.POSTGRES_SERVER, "pg:5432")
    shared = site.runtime(
        "odoo-shared", site.database("a", mine), site.database("b", theirs), server=server
    )
    site.runtime("odoo-beta", site.database("c", theirs), server=server)
    derive(site.scan, [shared, server])
    RoleCapability.objects.filter(role__key="developer", capability="discover_hosts").update(
        level="all"
    )  # a server has no environment: only someone who reviews scans sees it
    user = make_user("ann")
    Grant.objects.create(user=user, role=Role.objects.get(key="developer"), client=acme)
    api = api_as(user)
    response = api.get("/api/v1/models/discovery.resource/")
    rows = {r["name"]: r for r in response.json()["results"]}
    runtime, pg = rows["odoo-shared"]["derived"], rows["pg:5432"]["derived"]
    assert runtime["members"] == [member(mine)] and "odoo-beta" not in rows
    assert (runtime["shared"], runtime["isolation"]) == (True, "needs_separation")  # not secret
    assert pg["members"] == [member(mine)] and pg["shared_by"] == ["odoo-shared"]
    assert (pg["shared"], pg["isolation"]) == (True, "needs_separation")
    assert "odoo-beta" not in response.content.decode() and "Beta" not in response.content.decode()
    detail = api.get(f"/api/v1/models/discovery.resource/{server.pk}").json()["derived"]
    assert detail["members"] == [member(mine)] and detail["shared_by"] == ["odoo-shared"]
    admin = (
        api_as(make_admin("boss"))
        .get(f"/api/v1/models/discovery.resource/{server.pk}")
        .json()["derived"]
    )
    assert admin["members"] == [member(mine), member(theirs)]
    assert admin["shared_by"] == ["odoo-beta", "odoo-shared"]
