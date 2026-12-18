"""Helpers moved out of test_u5c3a.py (MOD1 part 4b)."""

import json
from typing import Any

from base.audit.models import AuditEvent
from base.tenancy.models import Environment, Project
from discovery.models import Resource

from .discovery_adoption_helpers import res


def ids(*names: str) -> list[int]:
    return [res("database", name).pk for name in names]


def counts() -> dict[str, Any]:
    """Everything a preview must leave alone."""
    return {
        "audit": AuditEvent.objects.count(),
        "projects": Project.objects.count(),
        "environments": Environment.objects.count(),
        "resources": sorted(
            (r.pk, r.state, r.environment_id, json.dumps(r.derived, sort_keys=True))
            for r in Resource.objects.all()
        ),
    }
