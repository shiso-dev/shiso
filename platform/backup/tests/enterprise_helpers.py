"""Backups as they are stored, with what Odoo had written about its subscription."""

import secrets
from datetime import UTC, date, datetime, timedelta
from typing import Any

from django.utils import timezone

from backup.models import Backup
from base.tests.authority_helpers import api_as
from discovery.models import Resource

from .backup_helpers import SHA, database

RESOURCES = "/api/v1/models/discovery.resource/"
KINDS = {"enterprise_ends_soon", "enterprise_ended", "enterprise_not_checked", "same_odoo_id"}


def today() -> date:
    return datetime.now(UTC).date()


def backed_up(env: Any, days: int | None = 200, *, of: Resource | None = None, **more: Any) -> Any:
    """A complete backup of just now; in its database Odoo Enterprise ends in `days` days."""
    now = timezone.now()
    db = of or database(env)
    return Backup.objects.create(**{
        "environment": env, "environment_name": env.name, "project_name": env.project.name,
        "client_name": env.client.name, "database": db, "database_name": db.name,
        "step_id": "step-1", "state": "captured", "complete": True, "manifest_sha256": SHA,
        "name": f"20261224T021000Z-{secrets.token_hex(4)}", "started_at": now,
        "data_as_of": now, "received_at": now, "enterprise": True, "enterprise_reason": "renewal",
        "enterprise_until": None if days is None else today() + timedelta(days=days),
        "odoo_checked_at": now - timedelta(days=2), **more,
    })  # fmt: skip


def shown(user: Any, env: Any) -> Any:
    """The row "Odoo Enterprise" of the environment's database, as this person gets it."""
    answer = api_as(user).get(f"{RESOURCES}{database(env).pk}")
    assert answer.status_code == 200, answer.data
    return answer.json()["odoo_enterprise"]


def rows(user: Any, kind: str = "") -> list[dict[str, Any]]:
    """What Attention tells this person about Odoo Enterprise."""
    answer = api_as(user).get("/api/v1/attention", {"page_size": 100})
    assert answer.status_code == 200, answer.data
    wanted = {kind} if kind else KINDS
    return [row for row in answer.json()["results"] if row["kind"] in wanted]
