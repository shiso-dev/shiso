"""Hosts, scans, resources, relations and drift proposals on the generic model API (MOD0 part 2b).

Written before the code (`.tmp/mod0/2b-failing-first.txt`). Each rule is asserted on the generic
URL (the old per-model URLs are gone: MOD0 part 3b).
"""

from typing import Any

import pytest

from base.accounts.models import Grant, IdempotencyRecord, Role, RoleCapability
from base.audit.models import AuditEvent
from base.tests.invitations_grants_helpers import api_as, make_user
from discovery.models import DriftProposal
from fleet.agents.models import EnrollmentToken, Host

from .discovery_adoption_helpers import Ctx, res

pytestmark = pytest.mark.django_db

HOST = "/api/v1/models/agents.host"
SCAN = "/api/v1/models/discovery.scan"
RES = "/api/v1/models/discovery.resource"
REL = "/api/v1/models/discovery.relation"
PROP = "/api/v1/models/discovery.driftproposal"
CAND = "/api/v1/models/discovery.candidate"


@pytest.fixture
def c() -> Ctx:
    return Ctx()


def role_level(capability: str, level: str, role: str = "developer") -> None:
    RoleCapability.objects.filter(role__key=role, capability=capability).update(level=level)


def developer(name: str, client: Any, **levels: str) -> Any:
    for capability, level in levels.items():
        role_level(capability, level)
    user = make_user(name)
    Grant.objects.create(user=user, role=Role.objects.get(key="developer"), client=client)
    return user


def denied(action: str = "api.denied") -> int:
    return AuditEvent.objects.filter(action=action, outcome="denied").count()


# --- hosts -----------------------------------------------------------------------------------


def test_reading_hosts_needs_discover_hosts(c: Ctx):
    user = developer("d1", c.a, discover_hosts="none")
    for url in (f"{HOST}/", f"{HOST}/{c.host.pk}", f"{SCAN}/", f"{CAND}/"):
        assert api_as(user).get(url).status_code == 403, url
    role_level("discover_hosts", "all")
    for url in (f"{HOST}/", f"{HOST}/{c.host.pk}", f"{SCAN}/", f"{CAND}/"):
        assert api_as(user).get(url).status_code == 200, url


def test_host_writes_follow_add_servers_and_a_refusal_is_audited(c: Ctx):
    user = developer("d1", c.a, discover_hosts="all")
    api = api_as(user)
    assert api.post(f"{HOST}/", {"name": "x"}, format="json").status_code == 403
    assert api.patch(f"{HOST}/{c.host.pk}", {"name": "x"}, format="json").status_code == 403
    assert denied() == 2 and Host.objects.get(pk=c.host.pk).name == "debian"
    role_level("add_servers", "all")
    made = api.post(f"{HOST}/", {"name": "x"}, format="json", HTTP_IDEMPOTENCY_KEY="k1")
    again = api.post(f"{HOST}/", {"name": "x"}, format="json", HTTP_IDEMPOTENCY_KEY="k1")
    assert (made.status_code, again.status_code) == (201, 201)
    assert made.json()["id"] == again.json()["id"] and Host.objects.filter(name="x").count() == 1
    edited = api.patch(f"{HOST}/{c.host.pk}", {"location": "Muscat"}, format="json")
    assert edited.status_code == 200 and edited.json()["location"] == "Muscat"
    assert AuditEvent.objects.filter(action="host.updated").count() == 1


def test_a_host_has_no_put_or_delete_route_and_takes_no_undeclared_field(c: Ctx):
    api = c.admin_api
    for method in (api.put, api.delete):
        assert method(f"{HOST}/{c.host.pk}", {}, format="json").status_code == 405
    response = api.patch(f"{HOST}/{c.host.pk}", {"state": "revoked"}, format="json")
    assert response.status_code == 400 and Host.objects.get(pk=c.host.pk).state != "revoked"


def test_the_enrolment_token_is_one_time_and_never_read_back(c: Ctx):
    api = c.admin_api
    url = f"{HOST}/{c.host.pk}/actions/enrollment-tokens"
    first = api.post(url, {}, format="json", HTTP_IDEMPOTENCY_KEY="t1")
    assert first.status_code == 201 and first["Cache-Control"] == "no-store"
    raw = first.json()["token"]
    replay = api.post(url, {}, format="json", HTTP_IDEMPOTENCY_KEY="t1")
    assert replay.status_code == 201 and replay.json()["token"] == raw
    assert EnrollmentToken.objects.filter(host=c.host).count() == 1
    assert all(raw not in r.payload for r in IdempotencyRecord.objects.all())  # encrypted at rest
    for read in (
        f"{HOST}/",
        f"{HOST}/{c.host.pk}",
    ):
        assert raw not in api.get(read).content.decode()
    assert api.post(f"{HOST}/{c.host.pk}/actions/nonsense", {}, format="json").status_code == 404


@pytest.mark.parametrize("who", ["discoverer", "adder"])
def test_the_enrolment_token_and_revoke_are_refused_with_a_denial_row(c: Ctx, who: str):
    user = developer("d1", c.a, discover_hosts="all")
    if who == "adder":
        role_level("add_servers", "all")
    api = api_as(user)
    revoke = api.post(f"{HOST}/{c.host.pk}/actions/revoke", {}, format="json")
    assert revoke.status_code == 403 and Host.objects.get(pk=c.host.pk).state != "revoked"
    token = api.post(f"{HOST}/{c.host.pk}/actions/enrollment-tokens", {}, format="json")
    assert token.status_code == (201 if who == "adder" else 403)
    assert EnrollmentToken.objects.count() == (1 if who == "adder" else 0)
    assert denied() == (1 if who == "adder" else 2)


def test_revoke_through_the_generic_route(c: Ctx):
    api = c.admin_api
    response = api.post(f"{HOST}/{c.host.pk}/actions/revoke", {}, format="json")
    assert response.status_code == 200 and response.json()["state"] == "revoked"
    assert api.post(f"{HOST}/{c.host.pk}/actions/revoke", {}, format="json").status_code == 400


# --- scans, relations, candidates ------------------------------------------------------------


def test_scans_relations_and_candidates_take_no_write(c: Ctx):
    api = c.admin_api
    scan = api.get(f"{SCAN}/").json()["results"][0]["id"]
    for base in (SCAN, REL, CAND):
        assert api.post(f"{base}/", {}, format="json").status_code == 405, base
    for method in (api.put, api.patch, api.delete):
        assert method(f"{SCAN}/{scan}", {}, format="json").status_code == 405


def test_unassigned_findings_are_for_installation_wide_roles_only(c: Ctx):
    user = developer("q", c.a, discover_hosts="none")
    other = res("database", "beta_prod")
    assert api_as(user).get(f"{RES}/").json()["results"] == []
    assert api_as(user).get(f"{RES}/{other.pk}").status_code == 404
    assert api_as(user).get(f"{CAND}/").status_code == 403
    role_level("discover_hosts", "all")  # an administrator raises the role
    seen = {r["name"] for r in api_as(user).get(f"{RES}/").json()["results"]}
    assert {"acme_main", "beta_prod"} <= seen
    assert {r["name"] for r in api_as(user).get(f"{CAND}/").json()["results"]} >= seen & {
        "acme_main"
    }


# --- resources: adoption actions -------------------------------------------------------------


def test_resource_actions_replay_with_a_key(c: Ctx):
    db = res("database", "acme_main")
    body = {"environment": c.env_a.pk}
    first = c.admin_api.post(f"{RES}/{db.pk}/actions/accept", body, format="json",
                             HTTP_IDEMPOTENCY_KEY="a1")  # fmt: skip
    again = c.admin_api.post(f"{RES}/{db.pk}/actions/accept", body, format="json",
                             HTTP_IDEMPOTENCY_KEY="a1")  # fmt: skip
    assert first.status_code == again.status_code == 200 and first.json() == again.json()
    assert AuditEvent.objects.filter(action="discovery.resource_accepted").count() == 1
    unadopted = c.admin_api.post(f"{RES}/{db.pk}/actions/unadopt", {}, format="json")
    assert unadopted.status_code == 200 and unadopted.json()["state"] == "candidate"


def test_another_clients_resource_is_404_for_every_action_name(c: Ctx):
    user = developer("ann", c.a, adopt_inventory="assigned", discover_hosts="all")
    api = api_as(user)
    c.admin_api.post(f"{RES}/{res('database', 'beta_prod').pk}/actions/accept",
                     {"environment": c.env_b.pk}, format="json")  # fmt: skip
    beta = res("database", "beta_prod")
    for verb in ("accept", "edit", "reject", "unadopt", "undeclared"):
        for url in (
            f"{RES}/{beta.pk}/actions/{verb}",
            f"/api/v1/models/discovery.resource/{beta.pk}/actions/{verb}",
        ):
            assert api.post(url, {"environment": c.env_a.pk}, format="json").status_code == 404, url
    assert res("database", "beta_prod").environment_id == c.env_b.pk
    assert api.post(f"{RES}/{res('database', 'acme_main').pk}/actions/undeclared",
                    {}, format="json").status_code == 404  # fmt: skip


def test_an_adoption_the_role_may_not_make_is_refused_by_the_engine_with_a_denial_row(c: Ctx):
    c.adopt_f2()
    user = developer("ann", c.a, adopt_inventory="none", discover_hosts="all")
    api = api_as(user)
    db = res("database", "acme_main")
    for verb in ("edit", "unadopt"):
        response = api.post(f"{RES}/{db.pk}/actions/{verb}", {}, format="json")
        assert response.status_code == 403, verb
    assert denied() == 2 and res("database", "acme_main").state == "adopted"


def test_a_scoped_adopter_cannot_set_a_field_hidden_from_their_role(c: Ctx):
    """`corrections` is a host-level field: only an administrator may send it (G19 trimming)."""
    api = api_as(developer("ann", c.a, adopt_inventory="assigned", discover_hosts="all"))
    db = res("database", "acme_main")
    body = {"environment": c.env_a.pk, "corrections": {"version": "18.0"}}
    response = api.post(f"{RES}/{db.pk}/actions/accept", body, format="json")
    assert response.status_code == 400
    assert response.json() == {"corrections": ["This field cannot be set."]}
    assert res("database", "acme_main").state == "candidate"
    assert not AuditEvent.objects.filter(action="discovery.resource_accepted").exists()
    runtime = res("runtime", "odoo19.service")
    admin = c.admin_api.post(f"{RES}/{runtime.pk}/actions/accept",
                             {"corrections": {"version": "18.0"}}, format="json")  # fmt: skip
    assert admin.status_code == 200 and res("runtime", "odoo19.service").corrections


# --- list-level adoption actions -------------------------------------------------------------


def test_the_guided_adoption_actions_are_list_level(c: Ctx):
    ids = [res("database", "acme_main").pk]
    body = {"resources": ids, "environment": c.env_a.pk}
    generic = c.admin_api.post(f"{RES}/actions/adoption-preview", body, format="json")
    assert generic.status_code == 200
    assert res("database", "acme_main").state == "candidate"  # a preview writes nothing
    related = c.admin_api.get(f"{RES}/actions/adoption-related?resources={ids[0]}")
    assert related.status_code == 200
    many = c.admin_api.post(
        f"{RES}/actions/adopt-many", body, format="json", HTTP_IDEMPOTENCY_KEY="m1"
    )
    replay = c.admin_api.post(
        f"{RES}/actions/adopt-many", body, format="json", HTTP_IDEMPOTENCY_KEY="m1"
    )
    assert many.status_code == replay.status_code == 200 and many.json() == replay.json()
    assert res("database", "acme_main").state == "adopted"
    assert c.admin_api.post(f"{RES}/actions/undeclared", {}, format="json").status_code == 404
    assert c.admin_api.get(f"{RES}/actions/adopt-many").status_code == 405


def test_guided_adoption_is_refused_for_a_role_without_adopt_inventory(c: Ctx):
    api = api_as(developer("ann", c.a, adopt_inventory="none", discover_hosts="all"))
    ids = [res("database", "acme_main").pk]
    body = {"resources": ids, "environment": c.env_a.pk}
    for url in (f"{RES}/actions/adoption-preview", f"{RES}/actions/adopt-many"):
        assert api.post(url, body, format="json").status_code == 403, url
    related = api.get(f"{RES}/actions/adoption-related?resources={ids[0]}")
    assert related.status_code == 403
    assert denied() == 3 and res("database", "acme_main").state == "candidate"


# --- proposals -------------------------------------------------------------------------------


def test_proposals_read_and_resolve_through_the_generic_route(c: Ctx):
    c.adopt_f2()
    runtime = res("runtime", "odoo19.service")
    drift = {"http_port": {"from": runtime.attributes.get("http_port"), "to": "9"}}
    mine, theirs = (
        DriftProposal.objects.create(resource=runtime, scan=runtime.last_scan, changes=drift)
        for _ in range(2)
    )
    ok = c.admin_api.post(f"{PROP}/{mine.pk}/actions/reject", {}, format="json")
    assert ok.status_code == 200 and ok.json()["state"] == "rejected"
    old = c.admin_api.post(
        f"/api/v1/models/discovery.driftproposal/{theirs.pk}/actions/reject", {}, format="json"
    )
    assert old.status_code == 200
    assert (
        c.admin_api.post(f"{PROP}/{mine.pk}/actions/nonsense", {}, format="json").status_code == 404
    )
    api = api_as(developer("ann", c.a, adopt_inventory="assigned", discover_hosts="all"))
    other = DriftProposal.objects.create(resource=runtime, scan=runtime.last_scan, changes=drift)
    for verb in ("accept", "reject"):
        assert api.post(f"{PROP}/{other.pk}/actions/{verb}", {}, format="json").status_code == 404
