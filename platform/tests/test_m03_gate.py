"""Discovery, end to end (`pytest -m discovery_gate`; runs in the CI test job).

The part of the M03 exit that runs without systemd, Docker or the owner's Odoo images. Scans are
started through `/api/v1/` by the M02 world's administrator, run by the real dispatcher, Temporal
worker and `HostDiscoveryWorkflow`, answered by a thread that stands in for the agent with the
outputs the real agent recorded against the stub fixtures F1-F6 (`tests/data/discovery`), and
judged by the API and the database. One test runs the built Go agent itself (no helper, so every
host probe is unsupported). The Go half of the guards (redaction, the planted secret, the helper's
allow-list) runs here as `go test` over the same fixtures' `expected/stub/*.json`. A real agent and
helper on real systemd and Docker fixtures, the no-mutation fingerprint and the search for the
planted secret in journald and the bbolt journal are `scripts/acceptance/m03_gate.sh` (real mode:
the owner's images). Each test has a positive control: the same flow finds what it should when
nothing is wrong.
"""

import importlib.util
import json
import os
import secrets
import shutil
import subprocess
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from django.apps import apps
from django.db import transaction

from base.accounts.models import RoleCapability
from base.configuration.models import Setting
from base.configuration.values import forget
from base.tests.a5_harness import make_worker, platform, wait_until
from base.tests.environment import PLATFORM_DIR
from base.tests.m02_world import World, ok
from base.tests.outbox_helpers import committed, dispatch_once
from base.tests.workflow_helpers import outcome
from discovery.models import DriftProposal, Relation, Resource, Scan
from discovery.tests.m02_world import world
from fleet.agents.models import Agent as AgentRow
from fleet.agents.models import AgentTask, Host
from fleet.agents.tasks import OBSERVATION_TYPES
from fleet.operations.models import Approval, Operation, ResourceLease
from fleet.tests.a5_harness import Agent
from fleet.tests.agents_helpers import make_agent as enrolled_agent
from fleet.tests.discovery_workflow_helpers import answering
from fleet.tests.m02_world import reap
from fleet.tests.outbox_helpers import workflow_id_of

pytestmark = [pytest.mark.discovery_gate, pytest.mark.integration]
world, reap = world, reap
make_worker, platform = make_worker, platform  # fixtures

DATA = Path(__file__).parent / "data" / "discovery"
TYPES = ("systemd", "compose", "odoo_files", "edge")
F2 = ("acme_main", "acme_staging", "beta_prod")


def recorded(host_os: str, odoo_files: str = "odoo_files") -> dict[str, dict[str, Any]]:
    """The four outputs the real agent recorded against the stub fixtures of `host_os`."""

    def load(t: str) -> dict[str, Any]:
        name = odoo_files if t == "odoo_files" else t
        return dict(json.loads((DATA / f"{host_os}-{name}.json").read_text()))

    return {f"discover.{t}": load(t) for t in TYPES}


def start_scan(w: World, host_id: int) -> Operation:
    """Through the API: no approval to wait for; the dispatcher starts the workflow."""
    body = ok(
        w.admin_api.post(
            "/api/v1/models/operations.operation/",
            {"action_type": "host.discover", "action_version": 1,
             "targets": [{"type": "host", "id": host_id}], "arguments": {}},
            format="json",
            HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex,
        ),
        202,
    )  # fmt: skip
    assert body["state"] == "queued"
    operation = Operation.objects.get(pk=body["id"])
    assert dispatch_once().returncode == 0
    return operation


def scan_of(w: World, host_id: int) -> Scan:
    operation = start_scan(w, host_id)
    assert outcome(workflow_id_of(operation)) == "succeeded"
    return Scan.objects.get(operation=operation)


def res(host: Host, kind: str, name: str) -> Resource:
    return Resource.objects.get(host=host, kind=kind, name=name)


def snapshot(*hosts: Host) -> set[tuple[int, str]]:
    return set(Resource.objects.filter(host__in=hosts).values_list("id", "identity"))


@pytest.fixture
def hosts() -> Iterator[tuple[AgentRow, AgentRow]]:
    (deb, _), (ubu, _) = enrolled_agent(), enrolled_agent()
    yield deb, ubu


@pytest.fixture
def adopt_levels() -> Iterator[None]:
    yield
    RoleCapability.objects.filter(role__key="developer", capability="adopt_inventory").update(
        level="none"
    )
    RoleCapability.objects.filter(role__key="developer", capability="discover_hosts").update(
        level="none"
    )


# --- the agent half of the guards, on the stub fixtures ---------------------------------------


def test_the_agent_side_guards_hold_on_the_stub_fixtures():
    """Redaction (`TestThePlantedSecretReachesNoOutput`: four task types, three fake hosts, the
    secret in configurations, a command line, container environments, labels, cron and a timer),
    the field allow-list, the helper's allow-list and symlink refusals, and the facts of F1-F6
    against `expected/stub`. A positive control is inside them: the secret is in every fake host."""
    go = shutil.which("go") or "/usr/local/go/bin/go"
    if not Path(go).exists():
        if os.environ.get("CI"):
            pytest.fail("Go is required for the M03 gate")
        pytest.skip("Go is not installed")
    done = subprocess.run(
        [go, "test", "-count=1", "./internal/discover", "./internal/helper", "./internal/taskrun"],
        cwd=PLATFORM_DIR.parent / "agent",
        capture_output=True,
        text=True,
        timeout=900,
    )
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-1500:]
    assert done.stdout.count("ok ") == 3


# --- 1. the scan, the candidate inventory, partial and unsupported -----------------------------


@committed
def test_scans_of_the_debian_and_ubuntu_fixtures_give_the_expected_candidates_without_mutation(
    world, reap, make_worker, hosts, capsys
):
    w, (deb, ubu) = world, hosts
    make_worker()
    leases_before = ResourceLease.objects.count()  # a scan observes only: it leases nothing (MR6)
    with (
        answering(deb, recorded("debian", "odoo_files-mirrored")),
        answering(ubu, recorded("ubuntu")),
    ):
        first, second = scan_of(w, deb.host_id), scan_of(w, ubu.host_id)

    # F1-F4 (debian) and F5-F6 (ubuntu): the facts the C3 script reads from a real run
    checker = importlib.util.spec_from_file_location(
        "c3_check", PLATFORM_DIR.parent / "scripts" / "acceptance" / "c3_check.py"
    )
    assert checker and checker.loader
    module = importlib.util.module_from_spec(checker)
    checker.loader.exec_module(module)
    failures = module.main(deb.host_id, ubu.host_id)
    printed = capsys.readouterr().out
    assert failures == 0 and printed.count("PASS") >= 13, printed

    # read-only by construction: observation task types only, no lease, no approval
    tasks = AgentTask.objects.filter(operation__in=[first.operation, second.operation])
    assert tasks.count() == 8 and set(tasks.values_list("type", flat=True)) <= OBSERVATION_TYPES
    held = ResourceLease.objects.filter(released_at__isnull=True)
    assert not held.exists() and ResourceLease.objects.count() == leases_before
    assert not Approval.objects.filter(operation__in=[first.operation, second.operation]).exists()

    # partial and unsupported stay usable inventory
    assert (first.partial, second.partial) == (True, True)  # every stub scan is partial (C3 note 9)
    assert first.probes["odoo_files.configs"]["status"] == "ok"  # control: F1 is read in full
    assert second.probes["odoo_files.configs"]["status"] == "denied"  # F5
    assert second.probes["compose.docker"]["status"] == "unsupported"  # F6
    shop = res(ubu.host, "runtime", "odoo-shop.service").attributes  # F5
    assert shop["config_status"] == "denied" and shop["missing_permissions"] == ["/opt/shop/*.conf"]
    assert Resource.objects.filter(host=ubu.host, kind="route").exists()
    assert (
        not Resource.objects.exclude(state="candidate")
        .filter(host__in=[deb.host, ubu.host])
        .exists()
    )  # nothing is adopted by a scan
    assert {"runtime", "database", "filestore", "route", "postgres_server"} <= set(
        Resource.objects.filter(host__in=[deb.host, ubu.host]).values_list("kind", flat=True)
    )
    listed = ok(w.admin_api.get("/api/v1/models/discovery.resource/"))
    assert {r["name"] for r in listed} >= {"odoo18.service", "odoo19.service", "shop/odoo", *F2}
    # a user whose role lacks discover_hosts can neither scan nor target a host (control above)
    refused = w.proj_api.post(
        "/api/v1/models/operations.operation/",
        {"action_type": "host.discover", "action_version": 1,
         "targets": [{"type": "host", "id": deb.host_id}], "arguments": {}},
        format="json",
        HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex,
    )  # fmt: skip
    assert (
        refused.status_code == 400
        and w.proj_api.get("/api/v1/models/discovery.scan/").status_code == 403
    )


# --- 2. repeated scans: stable identities --------------------------------------------------------


@committed
def test_repeated_scans_create_no_resource_and_a_recreated_container_keeps_its_identity(
    world, reap, make_worker, hosts
):
    w, (deb, _) = world, hosts
    make_worker()
    answers = recorded("debian", "odoo_files-mirrored")
    with answering(deb, answers):
        first = scan_of(w, deb.host_id)
        known = snapshot(deb.host)
        again = scan_of(w, deb.host_id)
        assert snapshot(deb.host) == known  # control: the same host twice, nothing new
        relations = Relation.objects.filter(source__host=deb.host).count()
        for c in answers["discover.compose"]["containers"]["items"]:
            c["name"] += "-recreated"  # recreated: a new name (and ID), the same project/service
        third = scan_of(w, deb.host_id)
    assert snapshot(deb.host) == known and len(known) >= 10
    assert Relation.objects.filter(source__host=deb.host).count() == relations
    shop = res(deb.host, "runtime", "shop/odoo")
    assert shop.identity.endswith(":compose:shop/odoo") and shop.status["container"].endswith(
        "-recreated"
    )
    assert (shop.first_scan_id, shop.last_scan_id) == (first.pk, third.pk) and again.pk != third.pk
    assert shop.last_seen > shop.first_seen
    assert Scan.objects.filter(host=deb.host, state="succeeded").count() == 3


# --- 3. adoption is explicit, scoped, and records the shared runtime ------------------


@committed
def test_adoption_is_explicit_scoped_and_f2_records_both_clients_in_its_affected_scope(
    world, reap, make_worker, hosts, adopt_levels
):
    w, (deb, _) = world, hosts
    make_worker()
    with answering(deb, recorded("debian", "odoo_files-mirrored")):
        scan_of(w, deb.host_id)
    scan_of_rows = Resource.objects.filter(host=deb.host)
    assert scan_of_rows.count() and not scan_of_rows.exclude(state="candidate").exists()

    def post(api: Any, resource: Resource, verb: str, body: dict[str, Any] | None = None) -> Any:
        return api.post(
            f"/api/v1/models/discovery.resource/{resource.pk}/actions/{verb}",
            body or {},
            format="json",
        )

    env_a, env_b = w.a.envs["prod"]["id"], w.b.envs["prod"]["id"]
    # a developer without adopt_inventory accepts nothing (control for the next step)
    # (404, not 403: the candidate is outside this role's scope and the lookup comes first, 0007)
    assert post(w.a.dev_api, res(deb.host, "database", "acme_main"), "accept",
                {"environment": env_a}).status_code in (403, 404)  # fmt: skip
    for capability, level in (("adopt_inventory", "assigned"), ("discover_hosts", "all")):
        RoleCapability.objects.filter(role__key="developer", capability=capability).update(
            level=level
        )
    main = res(deb.host, "database", "acme_main")
    guessed = post(w.a.dev_api, main, "accept", {"environment": env_b})  # client B's environment
    assert (
        guessed.status_code == 400 and res(deb.host, "database", "acme_main").state == "candidate"
    )
    assert post(w.a.dev_api, main, "accept", {"environment": env_a}).status_code == 200  # control
    assert (
        post(w.a.dev_api, res(deb.host, "runtime", "odoo19.service"), "accept").status_code == 403
    )

    for name, env in (("acme_staging", env_a), ("beta_prod", env_b)):
        assert post(w.admin_api, res(deb.host, "database", name), "accept",
                    {"environment": env}).status_code == 200  # fmt: skip
    assert (
        post(w.admin_api, res(deb.host, "runtime", "odoo19.service"), "accept").status_code == 200
    )
    runtime = ok(
        w.admin_api.get(
            f"/api/v1/models/discovery.resource/{res(deb.host, 'runtime', 'odoo19.service').pk}"
        )
    )
    derived = runtime["derived"]
    assert derived["shared"] is True and derived["affected_scope"] == list(F2)
    assert derived["clients"] == sorted([w.a.client["id"], w.b.client["id"]])
    # client A's developer sees their part only, and not the dbfilter that names client B's prefix
    mine = {r["name"]: r for r in ok(w.a.dev_api.get("/api/v1/models/discovery.resource/"))}
    assert "beta_prod" not in mine and mine["odoo19.service"]["derived"]["databases"] == [
        "acme_main", "acme_staging"
    ]  # fmt: skip
    assert "beta" not in json.dumps(mine["odoo19.service"]["attributes"])

    # capabilities: adoption enables observe and logs, nothing else; each has a reason, a milestone
    caps = runtime["capabilities"]
    assert caps["observe"]["state"] == "enabled"
    assert {n for n, c in caps.items() if c["state"] == "enabled"} == {"observe", "logs"}
    assert all(c["reason"] and c["milestone"] for n, c in caps.items() if n != "observe")
    assert Resource.objects.filter(host=deb.host, state="adopted").count() == 4
    assert Resource.objects.filter(host=deb.host, kind="runtime", name="odoo18.service",
                                   state="candidate").exists()  # F1 was never accepted  # fmt: skip


# --- 4. drift is proposed and never applied; no secret reaches a table ----------------------------


def rows_holding(secret: str) -> int:
    return sum(
        secret in str(row) for model in apps.get_models() for row in model._default_manager.values()
    )


@committed
def test_a_changed_attribute_on_an_adopted_resource_is_a_proposal_and_a_typed_secret_is_refused(
    world, reap, make_worker, hosts
):
    w, (deb, _) = world, hosts
    make_worker()
    answers = recorded("debian", "odoo_files-mirrored")
    with answering(deb, answers):
        scan_of(w, deb.host_id)
        f1 = res(deb.host, "runtime", "odoo18.service")
        assert (
            w.admin_api.post(
                f"/api/v1/models/discovery.resource/{f1.pk}/actions/accept", {}, format="json"
            ).status_code
            == 200
        )
        before = f1.attributes
        config = next(c for c in answers["discover.odoo_files"]["configs"]["items"]
                      if c["path"] == "/opt/acme/odoo.conf")  # fmt: skip
        scan_of(w, deb.host_id)  # control: the same output again proposes nothing
        drift = DriftProposal.objects.filter(resource__host=deb.host)
        assert not drift.exists(), list(drift.values("changes"))
        config["fields"]["http_port"] = "8070"  # someone edited the file on the host
        scan_of(w, deb.host_id)
    f1.refresh_from_db()
    assert (f1.state, f1.attributes.get("http_port")) == ("adopted", before.get("http_port"))
    (proposal,) = DriftProposal.objects.filter(resource__host=deb.host, state="open")
    assert proposal.changes["http_port"]["to"] == "8070"
    assert (
        f1.last_scan_id == Scan.objects.filter(host=deb.host).latest("id").pk
    )  # evidence is fresh

    # a secret typed into an operator-editable field is refused, and no table holds it afterwards
    planted = "gate-" + secrets.token_hex(12)
    typed = w.admin_api.post(
        f"/api/v1/models/discovery.resource/{f1.pk}/actions/edit",
        {"version": planted},
        format="json",
    )
    assert typed.status_code == 400
    assert rows_holding(planted) == 0
    with transaction.atomic():  # control: the search finds it where it is
        Host.objects.create(name=planted, created_by=w.admin)
        assert rows_holding(planted) == 1
        transaction.set_rollback(True)
    assert rows_holding(planted) == 0

    accepted = w.admin_api.post(
        f"/api/v1/models/discovery.driftproposal/{proposal.pk}/actions/accept", {}, format="json"
    )
    assert accepted.status_code == 200
    f1.refresh_from_db()
    assert f1.attributes["http_port"] == "8070"  # only the operator's accept applies it


# --- 5. an unreachable agent: a failed scan with the reason ---------------------------------------


@committed
def test_an_agent_that_never_asks_for_the_task_fails_the_scan_with_the_ttl_reason(
    world, reap, make_worker, hosts
):
    w, (deb, _) = world, hosts
    # a task lives 2 s: far below what the screen accepts
    Setting.objects.filter(key="fleet.task_ttl_seconds").update(floor=1, value="2")
    forget()  # a bare update fires no save signal; the cached value would still be the old one
    make_worker()
    operation = start_scan(w, deb.host_id)  # nothing polls: the agent is offline
    assert outcome(workflow_id_of(operation)) == "failed"
    scan = Scan.objects.get(operation=operation)
    assert scan.state == "failed" and scan.reason.startswith("discover.systemd: expired")
    assert not Resource.objects.filter(host=deb.host).exists()


# --- 6. the built agent itself: no helper, so every host probe is unsupported ------------


@committed
def test_the_built_agent_without_a_helper_gives_a_partial_inventory_and_no_resource(
    world, reap, make_worker, platform, tmp_path
):
    w = world
    agent = Agent(tmp_path / "real", platform, w.admin, "m03")
    agent.start()
    make_worker()
    try:
        operation = start_scan(w, agent.host.pk)
        assert outcome(workflow_id_of(operation)) == "succeeded"
        scan = Scan.objects.get(operation=operation)
        assert scan.state == "succeeded" and scan.partial
        statuses = {k: v["status"] for k, v in scan.probes.items()}
        for probe in ("systemd.units", "compose.docker"):  # no helper socket: nothing is read
            assert statuses[probe] in ("error", "unsupported"), statuses
        assert not Resource.objects.filter(host=agent.host).exists()
        tasks = AgentTask.objects.filter(operation=operation)
        assert tasks.count() == 4 and {t.state for t in tasks} == {"succeeded"}
        assert set(tasks.values_list("type", flat=True)) <= OBSERVATION_TYPES
        wait_until(lambda: agent.proc is not None and agent.proc.poll() is None, "the agent", 5)
    finally:
        agent.stop()
