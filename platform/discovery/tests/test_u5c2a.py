"""U5c2a: servers catalogue API, derived client, add-server capability, host migration."""

from typing import Any

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test.utils import CaptureQueriesContext

from base.accounts.models import Grant, Role, RoleCapability
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from fleet.agents.models import Host
from fleet.tests.agents_helpers import make_host

from .discovery_access_helpers import seed_resource

pytestmark = pytest.mark.django_db
OLD_FIELDS = {
    "id", "name", "machine_id", "state", "created_by", "created_at", "enrolled_at", "revoked_at",
    "agent", "actions",
}  # fmt: skip


def developer(name: str, client, discover: bool = True):
    user = make_user(name)
    Grant.objects.create(user=user, role=Role.objects.get(key="developer"), client=client)
    if discover:
        RoleCapability.objects.filter(role__key="developer", capability="discover_hosts").update(
            level="all"
        )
    return user


def detail(api, host: Host) -> dict[str, Any]:
    response = api.get(f"/api/v1/models/agents.host/{host.pk}")
    assert response.status_code == 200
    return dict(response.json())


@pytest.mark.django_db(transaction=True)
def test_location_and_provider_migration_keeps_existing_hosts():
    executor = MigrationExecutor(connection)
    executor.migrate([("agents", "0002_one_task_per_step")])
    old = executor.loader.project_state([("agents", "0002_one_task_per_step")]).apps
    owner = make_user("migration-owner")
    legacy = old.get_model("agents", "Host").objects.create(name="legacy", created_by_id=owner.pk)
    step = [("agents", "0003_host_location_provider")]
    middle = MigrationExecutor(connection)
    middle.migrate(step)
    kept = (
        middle.loader.project_state(step).apps.get_model("agents", "Host").objects.get(pk=legacy.pk)
    )
    assert (kept.name, kept.location, kept.provider) == ("legacy", "", "")
    latest = MigrationExecutor(connection)  # discovery's stored columns come back with the rest
    latest.migrate(latest.loader.graph.leaf_nodes())
    host = Host.objects.get(pk=legacy.pk)
    assert (host.name, host.location, host.provider) == ("legacy", "", "")
    host.location, host.provider = "Muscat", "Contabo"
    host.save()
    assert Host.objects.filter(location="Muscat", provider="Contabo").count() == 1


def test_the_add_servers_capability_defaults_to_administrators(world):
    levels = dict(
        RoleCapability.objects.filter(capability="add_servers").values_list("role__key", "level")
    )
    assert levels["administrator"] == "all"
    assert {level for key, level in levels.items() if key != "administrator"} == {"none"}
    assert len(levels) == Role.objects.count()


def test_the_client_is_derived_for_one_several_and_no_client(world):
    api = api_as(make_admin("derive-admin"))
    none, one, several = make_host("none"), make_host("one"), make_host("several")
    seed_resource(one, "one-a", world.envs["A1-stg"])
    seed_resource(one, "one-a2", world.envs["A1-prod"])
    seed_resource(several, "several-a", world.envs["A1-stg"])
    seed_resource(several, "several-b", world.envs["B1-stg"])
    seed_resource(none, "candidate")  # found but not adopted
    assert detail(api, none)["client_name"] == "No client yet"
    assert detail(api, none)["client"] is None
    assert detail(api, none)["resource_count"] == 0
    assert detail(api, one)["client_name"] == world.a.name
    assert detail(api, one)["client"] == world.a.pk
    assert detail(api, one)["resource_count"] == 2
    assert detail(api, several)["client_name"] == "Several clients"
    assert detail(api, several)["client"] is None


def test_a_scoped_person_never_sees_the_name_of_a_client_outside_their_scope(world):
    admin_api = api_as(make_admin("scope-admin"))
    mine, theirs, mixed = make_host("mine"), make_host("theirs"), make_host("mixed")
    seed_resource(mine, "m", world.envs["A1-stg"])
    seed_resource(theirs, "t", world.envs["B1-stg"])
    seed_resource(mixed, "x-a", world.envs["A1-stg"])
    seed_resource(mixed, "x-b", world.envs["B1-stg"])
    api = api_as(developer("scoped-dev", world.a))
    assert detail(api, mine)["client_name"] == world.a.name
    assert detail(api, theirs)["client_name"] == "Several clients"
    assert detail(api, theirs)["client"] is None
    assert detail(api, mixed)["client_name"] == "Several clients"
    assert detail(admin_api, theirs)["client_name"] == world.b.name
    everything = api.get("/api/v1/models/agents.host/").content.decode()
    everything += api.get("/api/v1/models/agents.host/?group_by=client").content.decode()
    assert world.b.name not in everything


def test_grouping_counts_are_scoped_and_filter_the_same_rows(world):
    mine, theirs, _none = make_host("g-mine"), make_host("g-theirs"), make_host("g-none")
    seed_resource(mine, "gm", world.envs["A1-stg"])
    seed_resource(theirs, "gt", world.envs["B1-stg"])
    Host.objects.filter(pk=mine.pk).update(location="Muscat", provider="Contabo")
    Host.objects.filter(pk=theirs.pk).update(location="Muscat")
    api = api_as(developer("group-dev", world.a))
    groups = api.get("/api/v1/models/agents.host/?group_by=client").json()
    counts = {g["label"]: g["count"] for g in groups["groups"]}
    assert counts == {world.a.name: 1, "Several clients": 1, "No client yet": 1}
    assert groups["count"] == 3
    for group in groups["groups"]:
        rows = api.get("/api/v1/models/agents.host/", {"client": group["value"]}).json()["results"]
        assert len(rows) == group["count"]
        assert {row["client_name"] for row in rows} == {group["label"]}
    places = api.get("/api/v1/models/agents.host/?group_by=location").json()["groups"]
    assert {g["label"]: g["count"] for g in places} == {"Muscat": 2, "No location": 1}
    rows = api.get("/api/v1/models/agents.host/", {"location": ""}).json()["results"]
    assert [row["name"] for row in rows] == ["g-none"]


def test_the_list_runs_a_fixed_number_of_queries(world):
    api = api_as(make_admin("budget-admin"))
    for index in range(2):
        seed_resource(make_host(f"b{index}", enrolled=True), f"b{index}", world.envs["A1-stg"])
    api.get("/api/v1/models/agents.host/")
    with CaptureQueriesContext(connection) as small:
        api.get("/api/v1/models/agents.host/")
    for index in range(2, 8):
        seed_resource(make_host(f"b{index}", enrolled=True), f"b{index}", world.envs["B1-stg"])
    with CaptureQueriesContext(connection) as large:
        assert len(api.get("/api/v1/models/agents.host/").json()["results"]) >= 8
    assert len(large) == len(small)


def test_add_server_is_hidden_from_and_refused_to_a_non_administrator(world):
    api = api_as(developer("add-dev", world.a))
    assert api.get("/api/v1/views/agents.Host").json()["create"]["allowed"] is False
    host = make_host("existing")
    assert detail(api, host)["actions"]["edit"]["allowed"] is False
    before = Host.objects.count()
    forged = [
        api.post("/api/v1/models/agents.host/", {"name": "Forged", "location": "x"}, format="json"),
        api.post(f"/api/v1/models/agents.host/{host.pk}/actions/enrollment-tokens"),
        api.patch(f"/api/v1/models/agents.host/{host.pk}", {"name": "Renamed"}, format="json"),
        api.post(f"/api/v1/models/agents.host/{host.pk}/actions/revoke"),
    ]
    assert [r.status_code for r in forged] == [403, 403, 403, 403]
    assert Host.objects.count() == before
    host.refresh_from_db()
    assert (host.name, host.state) == ("existing", "pending")
    admin = api_as(make_admin("add-admin")).get("/api/v1/views/agents.Host").json()
    assert admin["create"]["allowed"] is True
    assert admin["resource"]["create_label"] == "Add server"


def test_the_capability_can_be_given_but_revoking_stays_administrator_only(world):
    admin_api = api_as(make_admin("grant-admin"))
    api = api_as(developer("capable-dev", world.a))
    patched = admin_api.patch(
        "/api/v1/role-capability-levels",
        {"role": "developer", "levels": {"add_servers": "all"}},
        format="json",
    )
    assert patched.status_code == 200, patched.content
    assert api.get("/api/v1/views/agents.Host").json()["create"]["allowed"] is True
    created = api.post(
        "/api/v1/models/agents.host/", {"name": "Added", "location": "Muscat"}, format="json"
    )
    assert created.status_code == 201
    host_id = created.json()["id"]
    assert (
        api.post(f"/api/v1/models/agents.host/{host_id}/actions/enrollment-tokens").status_code
        == 201
    )
    edited = api.patch(
        f"/api/v1/models/agents.host/{host_id}", {"provider": "Contabo"}, format="json"
    )
    assert edited.json()["provider"] == "Contabo"
    assert api.post(f"/api/v1/models/agents.host/{host_id}/actions/revoke").status_code == 403


def test_old_host_urls_and_fields_keep_working(world):
    api = api_as(make_admin("compat-admin"))
    created = api.post("/api/v1/models/agents.host/", {"name": "db-1"}, format="json")
    assert created.status_code == 201
    assert OLD_FIELDS <= set(created.json())
    host_id = created.json()["id"]
    assert (created.json()["location"], created.json()["provider"]) == ("", "")
    listing = api.get("/api/v1/models/agents.host/").json()
    assert {"count", "next", "previous", "results"} <= set(listing)
    assert OLD_FIELDS <= set(listing["results"][0])
    assert OLD_FIELDS <= set(api.get(f"/api/v1/models/agents.host/{host_id}").json())
    token = api.post(f"/api/v1/models/agents.host/{host_id}/actions/enrollment-tokens")
    assert token.status_code == 201
    assert set(token.json()) == {"host", "token", "expires_at", "platform_url", "release_key"}
    assert token.headers["Cache-Control"] == "no-store"
    revoked = api.post(f"/api/v1/models/agents.host/{host_id}/actions/revoke")
    assert revoked.status_code == 200
    assert revoked.json()["state"] == "revoked"
    assert api.get(f"/api/v1/models/agents.host/{host_id}").json()["actions"]["revoke"] == {
        "allowed": False,
        "reason": "This server is already revoked.",
    }
    assert (
        api.put(f"/api/v1/models/agents.host/{host_id}", {"name": "x"}, format="json").status_code
        == 405
    )
    assert api.delete(f"/api/v1/models/agents.host/{host_id}").status_code == 405


def test_edit_changes_only_name_location_and_provider(world):
    api = api_as(make_admin("edit-admin"))
    host = make_host("edit-me")
    for forged in ({"state": "enrolled"}, {"client_name": "x"}):  # read-only: a 400, not dropped
        assert (
            api.patch(f"/api/v1/models/agents.host/{host.pk}", forged, format="json").status_code
            == 400
        )
    response = api.patch(
        f"/api/v1/models/agents.host/{host.pk}", {"location": " Muscat "}, format="json"
    )
    assert response.status_code == 200
    host.refresh_from_db()
    assert (host.location, host.state) == ("Muscat", "pending")
