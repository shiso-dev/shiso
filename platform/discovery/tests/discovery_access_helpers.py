"""Helpers moved out of test_discovery_access.py (MOD1 part 4b)."""

from django.utils import timezone

from base.tenancy.models import Environment
from discovery.models import Resource, Scan
from fleet.agents.models import Host
from fleet.tests.agents_helpers import make_operation


def seed_resource(host: Host, name: str, env: Environment | None = None) -> Resource:
    scan = Scan.objects.create(operation=make_operation(), host=host)
    now = timezone.now()
    return Resource.objects.create(
        kind="runtime", identity=f"id-{name}", name=name, host=host, environment=env,
        state="adopted" if env else "candidate", first_seen=now, last_seen=now,
        first_scan=scan, last_scan=scan,
    )  # fmt: skip
