"""A small world for the record-rule tests: every model that has a scope, with rows only some
people may see, and the rows each person sees (`visible`). The snapshot in
`tests/data/rule_rows.json` was taken from the Python scope functions, before record rules."""

from datetime import timedelta
from types import SimpleNamespace
from typing import Any

from django.urls import get_resolver
from django.utils import timezone

from base.accounts.authority import AuthorityContext
from base.accounts.models import (
    AccountToken,
    ApiToken,
    Grant,
    PersonCapability,
    Role,
    SavedFilter,
    User,
)
from base.tests.invitations_grants_helpers import make_admin, make_user
from base.tracking import track
from base.view_engine.registry import VIEWSETS
from discovery.models import DriftProposal, Relation, Resource, Scan
from fleet.agents.models import Host
from fleet.operations.models import Operation, OperationTarget

MODELS = (
    "tenancy.Client", "tenancy.Project", "tenancy.Environment",
    "accounts.User", "accounts.Grant", "accounts.Invitation", "accounts.ServiceAccount",
    "accounts.Role", "accounts.ApiToken", "accounts.SavedFilter",
    "agents.Host", "operations.Operation",
    "discovery.Scan", "discovery.Resource", "discovery.Relation", "discovery.DriftProposal",
    "discovery.Candidate",
)  # fmt: skip


def people(world: Any) -> dict[str, User]:
    """The five people of part 1b, plus one who may discover servers."""

    def staff(name: str, role: str) -> User:
        user = make_user(name)
        Grant.objects.create(user=user, role=Role.objects.get(key=role), client=world.a)
        return user

    admin = make_admin("rule-admin")
    service = User.objects.create(
        username="rule-svc", is_service_account=True, service_account_owner=admin, is_active=True
    )
    Grant.objects.create(user=service, role=Role.objects.get(key="developer"), client=world.a)
    finder = staff("rule-finder", "developer")
    PersonCapability.objects.create(user=finder, capability="discover_hosts", level="all")
    return {
        "administrator": admin,
        "developer": staff("rule-dev", "developer"),
        "functional_consultant": staff("rule-fc", "functional_consultant"),
        "nobody": make_user("rule-nobody"),
        "service_account": service,
        "discoverer": finder,
    }


def operation(key: str, admin: User, *targets: dict[str, Any]) -> Operation:
    op = Operation.objects.create(
        principal=admin, action_type="x", action_version=1, idempotency_key=key,
        request_hash="0" * 64, targets=[],
    )  # fmt: skip
    for target in targets:
        OperationTarget.objects.create(operation=op, **target)
    return op


def build(world: Any, who: dict[str, User]) -> SimpleNamespace:
    admin, dev = who["administrator"], who["developer"]
    a, b, a1 = world.a, world.b, world.a1
    stg_a, stg_b = world.envs["A1-stg"], world.envs["B1-stg"]
    host = Host.objects.create(name="h1", created_by=admin)
    Host.objects.create(name="h2", created_by=admin)
    ops = {
        "client-a": operation("client-a", admin, {"target_client": a, "client": a}),
        "env-b": operation("env-b", admin, {"target_environment": stg_b, "client": b}),
        "project-a-client-b": operation(
            "project-a-client-b",
            admin,
            {"target_project": a1, "client": a},
            {"target_client": b, "client": b},
        ),  # fmt: skip
        "host": operation("host", admin, {"target_host": host}),
        "none": operation("none", admin),
        "client-a-host": operation(
            "client-a-host", admin, {"target_client": a, "client": a}, {"target_host": host}
        ),
    }
    scan = Scan.objects.create(operation=ops["host"], host=host, state=Scan.State.SUCCEEDED)
    now = timezone.now()

    def resource(name: str, kind: str, env: Any = None, state: str = "adopted") -> Resource:
        return Resource.objects.create(
            kind=kind, identity=name, name=name, host=host, environment=env, state=state,
            first_seen=now, last_seen=now, first_scan=scan, last_scan=scan,
        )  # fmt: skip

    db_a, db_b = resource("db-a", "database", stg_a), resource("db-b", "database", stg_b)
    serving = resource("runtime-serves-a", "runtime", None)
    files = resource("filestore-of-a", "filestore", None)
    free = resource("candidate-free", "runtime", None, "candidate")
    toward_b = resource("candidate-toward-b", "runtime", None, "candidate")
    away_b = resource("candidate-away-b", "filestore", None, "candidate")
    rows = [
        ("serves", serving, db_a), ("stored_in", db_a, files),
        ("serves", toward_b, db_b), ("stored_in", db_b, away_b),
    ]  # fmt: skip
    for kind, source, target in rows:
        Relation.objects.create(kind=kind, source=source, target=target, basis="x", last_scan=scan)
    for res in (db_a, db_b):
        DriftProposal.objects.create(resource=res, scan=scan, changes={})
    svc = who["service_account"]
    ApiToken.objects.create(
        service_account=svc, prefix="tok-aaaa", token_hash="a" * 64, created_by=admin
    )
    invited = make_user("rule-invited")
    invited.is_active = False
    invited.save()
    track(invited, None)
    AccountToken.objects.create(
        user=invited, token_hash="b" * 64, purpose="invite",
        expires_at=now + timedelta(days=1),
    )  # fmt: skip
    for owner, name, shared in ((admin, "mine-admin", False), (dev, "mine-dev", False),
                                (admin, "shared", True)):  # fmt: skip
        SavedFilter.objects.create(owner=owner, name=name, model="tenancy.client", shared=shared)
    return SimpleNamespace(free=free, ops=ops)


def label(obj: Any) -> str:
    kind = type(obj).__name__
    if kind == "Grant":
        return f"{obj.user.username}:{obj.role.key}"
    if kind == "Relation":
        return f"{obj.source.name}>{obj.kind}>{obj.target.name}"
    if kind == "DriftProposal":
        return str(obj.resource.name)
    if kind == "Scan":
        return str(obj.operation.idempotency_key)
    if kind == "Operation":
        return str(obj.idempotency_key)
    if kind == "Role":
        return str(obj.key)
    if kind == "ApiToken":
        return str(obj.prefix)
    if kind in ("AccountToken", "Invitation"):
        return str(obj.user.username)
    return str(getattr(obj, "username", None) or obj.name)


def visible(who: dict[str, User]) -> dict[str, dict[str, list[str]]]:
    """For each person and model, the sorted labels of the rows the model API's scope returns."""
    list(get_resolver().url_patterns)  # the routes fill VIEWSETS
    result: dict[str, dict[str, list[str]]] = {}
    for name, user in who.items():
        result[name] = {}
        for model in MODELS:
            api = VIEWSETS[model].api
            ctx = AuthorityContext.for_user(user, api.capability)
            result[name][model] = sorted(label(row) for row in api.rows(ctx, "list"))
    return result
