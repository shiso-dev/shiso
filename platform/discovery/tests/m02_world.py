"""m02_world: the part that needs discovery (MOD1 part 4b)."""

import uuid

import pytest
from django.utils import timezone

from base.accounts.models import Grant, Role
from base.tests.invitations_grants_helpers import make_user
from base.tests.m02_world import Side, World, _side, ensure_roles, ok, session_client
from base.tests.mfa_helpers import add_totp
from discovery.derive import derive
from discovery.models import DriftProposal, Relation, Resource, Scan


def _inventory(side: Side) -> None:
    """What a scan of the side's host found and the side adopted into its staging environment
    (adoption is C4; the rows are made directly). The names carry the side's client name."""
    scan = Scan.objects.create(
        operation_id=side.operation_id, host_id=side.host["id"], state=Scan.State.SUCCEEDED
    )
    now = timezone.now()
    rows = [
        Resource.objects.create(
            kind=kind,
            identity=f"{side.client['name']}-{kind}",
            name=f"{side.client['name']}-{kind}",
            host_id=side.host["id"],
            environment_id=side.envs["staging"]["id"],
            state=Resource.State.ADOPTED,
            first_seen=now,
            last_seen=now,
            first_scan=scan,
            last_scan=scan,
        )  # fmt: skip
        for kind in ("runtime", "database")
    ]
    Relation.objects.create(
        kind="serves", source=rows[0], target=rows[1], basis="x", last_scan=scan
    )
    proposal = DriftProposal.objects.create(
        resource=rows[0], scan=scan, changes={"port": {"from": 1, "to": 2}}
    )
    side.scan_id, side.resource_id, side.proposal_id = scan.pk, rows[0].pk, proposal.pk


def _legacy_sharing(a: Side, b: Side) -> None:
    """A legacy layout on A's host: A's runtime also serves a database of B's staging, and a
    PostgreSQL server holds both databases and is used by the runtime (V1P10). A may see its own
    part only: the `members` of both resources must name A's staging and nothing of B."""
    scan = Scan.objects.get(pk=a.scan_id)
    now = timezone.now()

    def make(kind: str, name: str, env_id: int | None) -> Resource:
        return Resource.objects.create(
            kind=kind, identity=f"{name}-legacy", name=name, host_id=a.host["id"],
            environment_id=env_id, state=Resource.State.ADOPTED, first_seen=now, last_seen=now,
            first_scan=scan, last_scan=scan,
        )  # fmt: skip

    runtime = Resource.objects.get(pk=a.resource_id)
    mine = Resource.objects.get(kind="database", host_id=a.host["id"])
    theirs = make("database", f"{b.client['name']}-legacy-db", b.envs["staging"]["id"])
    server = make("postgres_server", f"{a.client['name']}-pg", None)
    for kind, source, target in [
        ("serves", runtime, theirs), ("on_server", mine, server), ("on_server", theirs, server),
        ("uses_server", runtime, server),
    ]:  # fmt: skip
        Relation.objects.create(kind=kind, source=source, target=target, basis="x", last_scan=scan)
    derive(scan, [runtime, server])
    a.legacy_server_id = server.pk


@pytest.fixture
def world() -> World:
    """Use with a database mark; build it inside the test's transaction (or committed state)."""
    ensure_roles()
    tag = uuid.uuid4().hex[:8]
    admin, approver = make_user(f"admin-{tag}"), make_user(f"approver-{tag}")
    for user in (admin, approver):
        Grant.objects.create(user=user, role=Role.objects.get(key="administrator"))
        add_totp(user)  # administrator authority needs MFA (P08)
    admin_api = session_client(admin)
    a = _side(admin_api, f"alpha-{tag}")
    marker = f"zzbravo-{tag}"
    b = _side(admin_api, marker)
    proj_user = make_user(f"proj-a-{tag}")
    ok(
        admin_api.post(
            "/api/v1/models/accounts.grant/",
            {"user": proj_user.pk, "role": "developer", "project": a.project["id"]},
            format="json",
        ),
        201,
    )
    w = World(
        tag=tag,
        admin=admin,
        approver=approver,
        admin_api=admin_api,
        approver_api=session_client(approver),
        a=a,
        b=b,
        proj_user=proj_user,
        proj_api=session_client(proj_user),
        marker=marker,
    )
    w.a.operation_id = w.new_operation(a.dev_api, a.envs["staging"], "from-a")
    w.b.operation_id = w.new_operation(b.dev_api, b.envs["staging"], "from-b")
    for side in (w.a, w.b):
        _inventory(side)
    _legacy_sharing(w.a, w.b)
    return w
