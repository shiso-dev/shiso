"""C4: review and adoption (decisions 0056-0058). No processes: the API over the database, on the
inventory a scan of the stub debian host makes (outputs recorded from the real agent, as in
`test_discovery_ingest.py`). A user gets `adopt_inventory` only the way an administrator would give
it: by changing the role's `RoleCapability` row (no API edits it yet; carry-forward M05/M16)."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.utils import timezone

from base.accounts.models import Grant, Role, RoleCapability
from base.accounts.services import system_actor
from base.audit.models import AuditEvent
from base.tests.discovery_adoption_helpers import DBS
from base.tests.discovery_ingest_helpers import outputs
from base.tests.invitations_grants_helpers import api_as, make_user
from discovery import rescan, resolve
from discovery.capabilities import capabilities
from discovery.models import DriftProposal, Resource
from fleet.agents.models import Agent, Host
from fleet.operations.models import Operation, OutboxEvent
from fleet.tests.agents_helpers import make_agent, make_host

from .discovery_adoption_helpers import Ctx, res, scan
from .discovery_adoption_helpers import c as c

pytestmark = pytest.mark.django_db


def test_nothing_is_adopted_by_a_scan_and_a_rescan_changes_no_ownership(c: Ctx):
    assert not Resource.objects.exclude(
        state="candidate"
    ).exists()  # the first scan adopted nothing
    c.adopt_f2()
    before = {r.pk: (r.state, r.environment_id, r.corrections) for r in Resource.objects.all()}
    assert {s for s, _, _ in before.values()} == {"candidate", "adopted"}
    scan(c.host)
    scan(c.host)
    after = {r.pk: (r.state, r.environment_id, r.corrections) for r in Resource.objects.all()}
    assert after == before
    assert res("database", "beta_prod").environment_id == c.env_b.pk


def test_f2_a_shared_runtime_has_both_clients_in_its_affected_scope(c: Ctx):
    c.adopt_f2()
    derived = res("runtime", "odoo19.service").derived
    assert derived["shared"] is True and derived["clients"] == sorted([c.a.pk, c.b.pk])
    assert derived["affected_scope"] == list(DBS)
    assert {(e["database"], e["client"]) for e in derived["scope"]} == {
        ("acme_main", c.a.pk), ("acme_staging", c.a.pk), ("beta_prod", c.b.pk)
    }  # fmt: skip
    shown = c.admin_api.get(
        f"/api/v1/models/discovery.resource/{res('runtime', 'odoo19.service').pk}"
    ).json()
    assert shown["derived"]["clients"] == sorted([c.a.pk, c.b.pk]) and shown["state"] == "adopted"
    c.post(c.admin_api, res("database", "beta_prod"), "unadopt")  # B's database leaves
    assert res("runtime", "odoo19.service").derived["shared"] == "unknown"


def test_a_scoped_adopter_assigns_only_within_their_own_environments(c: Ctx):
    user = c.adopter("ann", c.a)
    api = api_as(user)
    db = res("database", "acme_main")
    guessed = c.post(api, db, "accept", {"environment": c.env_b.pk})  # client B's environment
    missing = c.post(api, db, "accept", {"environment": 2_000_000_000})
    assert guessed.status_code == missing.status_code == 400
    assert guessed.json() == missing.json() == {"environment": ["Unknown environment."]}
    assert res("database", "acme_main").state == "candidate"
    assert not AuditEvent.objects.filter(action="discovery.resource_accepted").exists()
    ok = c.post(api, db, "accept", {"environment": c.env_a.pk})
    assert ok.status_code == 200 and ok.json()["environment"] == c.env_a.pk
    # they may move it between their own environments, but not into B's
    assert c.post(api, db, "edit", {"environment": c.env_b.pk}).status_code == 400
    assert res("database", "acme_main").environment_id == c.env_a.pk


def test_a_scoped_adopter_does_not_see_the_other_clients_databases_on_the_shared_runtime(c: Ctx):
    c.adopt_f2()
    api = api_as(c.adopter("ann", c.a))
    listed = {r["name"]: r for r in api.get("/api/v1/models/discovery.resource/").json()["results"]}
    assert "beta_prod" not in listed and {"acme_main", "acme_staging"} <= set(listed)
    runtime = listed["odoo19.service"]  # the shared runtime is theirs to see, in their part only
    assert runtime["derived"]["databases"] == ["acme_main", "acme_staging"]
    assert runtime["derived"]["clients"] == [c.a.pk] and runtime["derived"]["shared"] is True
    beta = res("database", "beta_prod")
    rows, relations = (
        api.get("/api/v1/models/discovery.resource/").json()["results"],
        api.get("/api/v1/models/discovery.relation/").json()["results"],
    )
    assert beta.pk not in {r["id"] for r in rows} and "beta_prod" not in json.dumps(rows)
    # the runtime's config names every client it may serve (dbfilter ^(acme_.*|beta_.*)$)
    assert "beta" not in json.dumps(runtime["attributes"]), runtime["attributes"]
    shared = res("runtime", "odoo19.service")
    drift = {"dbfilter": {"from": "x", "to": "^beta_.*$"}}
    DriftProposal.objects.create(resource=shared, scan=shared.last_scan, changes=drift)
    assert "beta" not in json.dumps(
        api.get("/api/v1/models/discovery.driftproposal/").json()["results"]
    )
    assert all(beta.pk not in (rel["source"], rel["target"]) for rel in relations)
    assert api.get(f"/api/v1/models/discovery.resource/{beta.pk}").status_code == 404
    for verb in ("accept", "edit", "reject", "unadopt"):  # and cannot touch it by id
        assert c.post(api, beta, verb, {"environment": c.env_a.pk}).status_code == 404
    assert res("database", "beta_prod").environment_id == c.env_b.pk


def test_a_scoped_adopter_cannot_adopt_host_level_resources(c: Ctx):
    api = api_as(c.adopter("ann", c.a))
    runtime = res("runtime", "odoo19.service")
    assert c.post(api, runtime, "accept").status_code == 403
    assert res("runtime", "odoo19.service").state == "candidate"
    c.adopt_f2()
    assert c.post(api, runtime, "unadopt").status_code == 403


def test_a_user_without_adopt_inventory_cannot_accept_anything(c: Ctx):
    dev = make_user("dave")  # a developer: adopt_inventory is none in the seed
    Grant.objects.create(user=dev, role=Role.objects.get(key="developer"), client=c.a)
    for resource in Resource.objects.all():
        for verb in ("accept", "edit", "reject", "unadopt"):
            response = c.post(api_as(dev), resource, verb, {"environment": c.env_a.pk})
            # 404 for what the caller cannot see (0007: outside the scope is looked up first)
            assert response.status_code in (403, 404), (resource.name, verb)
    proposal = DriftProposal.objects.create(
        resource=res("runtime", "odoo18.service"), scan=c.scan_row, changes={"x": {}}
    )
    for verb in ("accept", "reject"):
        assert api_as(dev).post(
            f"/api/v1/models/discovery.driftproposal/{proposal.pk}/actions/{verb}"
        ).status_code in (403, 404)
    assert not Resource.objects.exclude(state="candidate").exists()
    assert not AuditEvent.objects.filter(action__startswith="discovery.resource_").exists()
    # a role at "request" asks, it does not adopt
    RoleCapability.objects.filter(role__key="developer", capability="adopt_inventory").update(
        level="request"
    )
    assert c.post(api_as(dev), res("database", "acme_main"), "accept").status_code in (403, 404)


def test_reject_unadopt_and_accept_again_follow_the_states(c: Ctx):
    db, api = res("database", "acme_main"), c.admin_api
    assert c.post(api, db, "unadopt").status_code == 409  # not adopted
    assert c.post(api, db, "accept").status_code == 400  # a database needs its environment
    assert (
        c.post(api, db, "reject").status_code == 200
        and res("database", "acme_main").state == "rejected"
    )
    scan(c.host)
    assert res("database", "acme_main").state == "rejected"  # a scan does not change it
    assert c.post(api, db, "reject").status_code == 409
    assert c.post(api, db, "accept", {"environment": c.env_a.pk}).status_code == 200
    assert c.post(api, db, "accept", {"environment": c.env_a.pk}).status_code == 409
    assert c.post(api, db, "unadopt").status_code == 200
    row = res("database", "acme_main")
    assert (row.state, row.environment_id) == ("candidate", None)
    assert c.post(api, db, "accept", {"environment": "x"}).status_code == 400
    assert c.post(api, db, "accept", {"environment": True}).status_code == 400
    assert c.post(api, db, "accept", {"nope": 1}).status_code == 400
    assert c.post(api, db, "reject", {"environment": c.env_a.pk}).status_code == 400
    assert (
        c.post(
            api, res("runtime", "odoo19.service"), "accept", {"environment": c.env_a.pk}
        ).status_code
        == 400
    )


def test_edit_keeps_the_evidence_and_the_corrected_edition_enables_deploy(c: Ctx):
    rt, api = res("runtime", "odoo19.service"), c.admin_api
    unknown = {"value": "unknown", "source": "image_name"}
    Resource.objects.filter(pk=rt.pk).update(
        attributes={**rt.attributes, "edition": unknown, "version": unknown}
    )
    assert c.post(api, rt, "accept").status_code == 200
    caps = capabilities(Resource.objects.get(pk=rt.pk), timezone.now())
    assert caps["deploy"]["state"] == "unsupported" and "edition" in caps["deploy"]["reason"]
    bad = c.post(api, rt, "edit", {"corrections": {"edition": "freeware"}})
    assert bad.status_code == 400
    good = c.post(api, rt, "edit", {"corrections": {"edition": "enterprise", "version": "19.0"}})
    assert good.status_code == 200
    row = Resource.objects.get(pk=rt.pk)
    assert row.corrections == {"edition": "enterprise", "version": "19.0"}
    assert row.attributes["edition"] == unknown  # the observed value is kept as evidence
    assert good.json()["capabilities"]["deploy"]["state"] == "available"
    scan(c.host)  # a scan neither overwrites nor loses the correction
    assert Resource.objects.get(pk=rt.pk).corrections == row.corrections
    event = AuditEvent.objects.filter(action="discovery.resource_edited").get()
    assert json.loads(event.detail["corrections_before"]) == {}
    assert json.loads(event.detail["corrections_after"]) == row.corrections


def test_capabilities_only_observe_is_ever_enabled(c: Ctx):
    make_agent(host=c.host)  # enabled observation also requires a live agent (U3c)
    now = timezone.now()
    for r in Resource.objects.all():  # every candidate
        caps = capabilities(r, now)
        assert caps["observe"]["state"] == "available"
        assert all(v["state"] != "enabled" for v in caps.values())
        assert set(caps) == {"observe", "logs", "restart", "deploy", "backup", "restore",
                             "console", "migration"}  # fmt: skip
    c.adopt_f2()
    runtime, db = res("runtime", "odoo19.service"), res("database", "acme_main")
    for r, on in ((runtime, {"observe", "logs"}), (db, {"observe"})):
        caps = capabilities(r, now)
        assert caps["observe"]["state"] == "enabled" and caps["observe"]["milestone"] == "M03"
        assert all(v["state"] != "enabled" for k, v in caps.items() if k not in on)
        assert all(v["reason"] and v["milestone"] for v in caps.values())
    caps = capabilities(runtime, now)
    # F2 serves databases of two environments, so restart waits for a separation plan (V1P10)
    assert caps["restart"]["state"] == "unsupported" and caps["restart"]["milestone"] == "M13"
    assert caps["restart"]["reason"] == "needs a separation plan"
    assert capabilities(db, now)["backup"]["state"] == "available"
    assert capabilities(db, now)["restart"]["state"] == "unsupported"  # a database is not a service
    stale = capabilities(runtime, now + timedelta(hours=1))
    assert stale["observe"]["state"] == "degraded"  # adopted, but the re-scans stopped seeing it
    api = c.admin_api.get(f"/api/v1/models/discovery.resource/{runtime.pk}").json()
    assert api["capabilities"]["observe"]["state"] == "enabled"
    c.post(c.admin_api, res("runtime", "odoo19.service"), "unadopt")
    assert capabilities(res("runtime", "odoo19.service"), now)["restart"]["state"] == "unknown"


def drifted() -> dict[str, Any]:
    changed = outputs("debian", "odoo_files-mirrored")
    cfg = next(
        x for x in changed["discover.odoo_files"]["configs"]["items"]
        if x["path"] == "/opt/acme/odoo.conf"
    )  # fmt: skip
    cfg["fields"]["http_port"] = "8070"
    return changed


def test_drift_proposals_are_accepted_or_rejected_explicitly(c: Ctx):
    rt = res("runtime", "odoo18.service")
    assert c.post(c.admin_api, rt, "accept").status_code == 200
    scan(c.host, drifted())
    (proposal,) = DriftProposal.objects.filter(resource=rt)
    assert proposal.changes == {"http_port": {"from": "8069", "to": "8070"}}
    assert Resource.objects.get(pk=rt.pk).attributes["http_port"] == "8069"
    url = f"/api/v1/models/discovery.driftproposal/{proposal.pk}"
    assert c.admin_api.post(f"{url}/actions/reject").json()["state"] == "rejected"
    assert Resource.objects.get(pk=rt.pk).attributes["http_port"] == "8069"
    assert c.admin_api.post(f"{url}/actions/accept").status_code == 409  # already resolved
    scan(c.host, drifted())  # the same change is not proposed again once rejected
    assert DriftProposal.objects.filter(resource=rt).count() == 1
    scan(c.host)  # the file went back: nothing to propose
    back = drifted()
    back["discover.odoo_files"]["configs"]["items"][0]["fields"]["dbfilter"] = "^x$"
    scan(c.host, back)
    newest = DriftProposal.objects.filter(resource=rt, state="open").latest("pk")
    accepted = c.admin_api.post(
        f"/api/v1/models/discovery.driftproposal/{newest.pk}/actions/accept"
    )
    assert accepted.status_code == 200 and accepted.json()["state"] == "accepted"
    row = Resource.objects.get(pk=rt.pk)
    assert row.attributes["dbfilter"] == "^x$" and row.state == "adopted"
    event = AuditEvent.objects.filter(action="discovery.proposal_accepted").get()
    assert event.actor_id == c.admin.pk and event.target_id == str(newest.pk)
    assert "dbfilter" in event.detail["changes"]


def test_a_proposal_that_says_the_resource_vanished_ends_the_adoption_when_accepted(c: Ctx):
    rt = res("runtime", "odoo18.service")
    c.post(c.admin_api, rt, "accept")
    gone = outputs("debian", "odoo_files-mirrored")
    units = gone["discover.systemd"]["units"]
    units["items"] = [u for u in units["items"] if u["unit"] != "odoo18.service"]
    scan(c.host, gone)
    (proposal,) = DriftProposal.objects.filter(resource=rt)
    assert (
        c.admin_api.post(
            f"/api/v1/models/discovery.driftproposal/{proposal.pk}/actions/accept"
        ).status_code
        == 200
    )
    assert Resource.objects.get(pk=rt.pk).state == "gone"


def test_every_change_is_audited_with_actor_target_before_and_after(c: Ctx):
    db = res("database", "acme_main")
    c.post(c.admin_api, db, "accept", {"environment": c.env_a.pk})
    c.post(c.admin_api, db, "unadopt")
    c.post(c.admin_api, res("database", "beta_prod"), "reject")
    events = list(
        AuditEvent.objects.filter(action__startswith="discovery.resource_").order_by("pk")
    )
    assert [e.action for e in events] == [
        "discovery.resource_accepted", "discovery.resource_unadopted",
        "discovery.resource_rejected",
    ]  # fmt: skip
    first = events[0]
    assert (first.actor_id, first.target_type, first.target_id) == (
        c.admin.pk, "discovery.resource", str(db.pk)
    )  # fmt: skip
    assert first.client_id == c.a.pk and first.detail["name"] == "acme_main"
    assert (first.detail["state_before"], first.detail["state_after"]) == ("candidate", "adopted")
    assert (first.detail["environment_before"], first.detail["environment_after"]) == (
        None, c.env_a.pk
    )  # fmt: skip
    undo = events[1].detail
    assert (undo["state_before"], undo["environment_before"], undo["environment_after"]) == (
        "adopted", c.env_a.pk, None
    )  # fmt: skip
    # a refused change leaves no success event
    c.post(api_as(make_user("nobody")), db, "accept", {"environment": c.env_a.pk})
    assert AuditEvent.objects.filter(action="discovery.resource_accepted").count() == 1


def test_an_environment_resolves_to_the_host_of_its_adopted_runtime(c: Ctx):
    assert resolve.hosts_for_environment(c.env_a.pk) == []
    c.post(c.admin_api, res("database", "acme_main"), "accept", {"environment": c.env_a.pk})
    assert resolve.hosts_for_environment(c.env_a.pk) == []  # the runtime is not adopted yet
    c.post(c.admin_api, res("runtime", "odoo19.service"), "accept")
    assert resolve.hosts_for_environment(c.env_a.pk) == [c.host]
    assert resolve.hosts_for_environment(c.env_b.pk) == []  # beta_prod is not adopted
    scan(make_host("other"))  # the same layout on a second host does not make it ambiguous
    assert resolve.hosts_for_environment(c.env_a.pk) == [c.host]


def slot_end() -> datetime:
    """The last second of the current 15-minute slot, when every host is due."""
    now = int(timezone.now().timestamp())
    return datetime.fromtimestamp(
        now - now % rescan.slot_seconds() + rescan.slot_seconds() - 1, UTC
    )


def test_rescans_are_spread_over_the_slot_and_a_host_starts_only_once_its_offset_passed(
    c: Ctx, monkeypatch: pytest.MonkeyPatch
):
    offsets = [rescan.offset(i) for i in range(1, 501)]
    assert all(0 <= o < rescan.slot_seconds() for o in offsets)
    per_minute = [sum(o // 60 == m for o in offsets) for m in range(13)]  # the last two stay free
    assert sum(per_minute) == 500
    assert max(per_minute) - min(per_minute) <= 12, per_minute  # 500 hosts: about 38 a minute
    make_agent(host=c.host)
    c.post(c.admin_api, res("runtime", "odoo19.service"), "accept")
    start = slot_end() - timedelta(seconds=rescan.slot_seconds() - 1)
    due = start + timedelta(seconds=rescan.offset(c.host.pk))
    if rescan.offset(c.host.pk):
        assert rescan.start_rescans(at=due - timedelta(seconds=1)) == 0  # not due yet
    assert rescan.start_rescans(at=due) == 1

    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("a host already started this slot is asked again")

    monkeypatch.setattr("fleet.operations.services.create_operation", refuse)
    assert rescan.start_rescans(at=slot_end()) == 0  # a later minute: filtered, no call at all


def test_the_rescan_starts_one_scan_per_host_with_adopted_resources_and_once_per_slot(c: Ctx):
    agent, _ = make_agent(host=c.host)
    assert rescan.start_rescans(at=slot_end()) == 0  # nothing is adopted: no host costs a scan
    c.post(c.admin_api, res("runtime", "odoo19.service"), "accept")
    Agent.objects.filter(pk=agent.pk).update(last_seen=timezone.now() - timedelta(minutes=5))
    assert rescan.start_rescans(at=slot_end()) == 0  # stale agent: no one collects tasks
    Agent.objects.filter(pk=agent.pk).update(last_seen=timezone.now())
    scan(make_host("quiet"))
    end = slot_end()  # every host's offset has passed
    assert rescan.start_rescans(at=end) == 1  # the debian host only
    assert rescan.start_rescans(at=end) == 0  # the same 15-minute slot: the same operation
    (operation,) = Operation.objects.filter(action_type="host.discover")
    assert operation.targets == [{"type": "host", "id": c.host.pk}] and operation.state == "queued"
    assert operation.principal == system_actor()  # decision 0170: no administrator is borrowed
    assert OutboxEvent.objects.filter(operation=operation).count() == 1
    revoked = make_host("revoked")  # a revoked host with an adopted resource is not scanned
    scan(revoked, outputs("debian", "odoo_files-mirrored"))
    Resource.objects.filter(host=revoked, name="odoo19.service").update(state="adopted")
    Host.objects.filter(pk=revoked.pk).update(state="revoked", revoked_at=timezone.now())
    assert rescan.start_rescans(at=slot_end()) == 0
    assert not Operation.objects.filter(targets=[{"type": "host", "id": revoked.pk}]).exists()
