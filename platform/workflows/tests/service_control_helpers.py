"""Helpers for the service-control tests (M06-7): an adopted Odoo service and what it serves."""

from datetime import timedelta
from typing import Any

from django.utils import timezone

from base.tenancy.models import Environment
from discovery.models import Relation, Resource, Scan
from fleet.agents.models import Host
from fleet.tests.agents_helpers import make_host, make_operation


def make_runtime(
    host: Host, unit: str, envs: list[Environment], isolation: str | None = None, flavor="systemd"
) -> Resource:
    """An adopted runtime serving one database per environment. `isolation` is what the last scan
    derived (needs_separation when more than one environment)."""
    scan = Scan.objects.create(operation=make_operation(), host=host)
    now = timezone.now()

    def resource(kind: str, name: str, **kw: Any) -> Resource:
        return Resource.objects.create(
            kind=kind, identity=f"h{host.pk}:{kind}:{name}", name=name, host=host, state="adopted",
            first_seen=now, last_seen=now, first_scan=scan, last_scan=scan, **kw,
        )  # fmt: skip

    members = [{"environment": e.pk, "project": e.project_id, "client": e.client_id} for e in envs]
    runtime = resource(
        "runtime", unit, flavor=flavor, attributes={"unit": unit},
        derived={"isolation": isolation or ("own" if len(envs) == 1 else "needs_separation"),
                 "members": members},
    )  # fmt: skip
    for env in envs:
        db = resource("database", f"db-{env.name}", environment=env)
        Relation.objects.create(kind="serves", source=runtime, target=db, basis="t", last_scan=scan)
    return runtime


def verb_op(user, verb: str, targets: list[dict[str, Any]], arguments=None, key="k"):
    from fleet.operations import services

    return services.create_operation(
        user, action_type=f"core.service.{verb}", action_version=1, targets=targets,
        arguments=arguments or {}, idempotency_key=key,
    )[0]  # fmt: skip


def host() -> Host:
    return make_host(enrolled=True)


LEASE_TTL = timedelta(minutes=5)
