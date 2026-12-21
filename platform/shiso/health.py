"""Liveness and readiness endpoints.

/healthz says only that the process runs. /readyz checks SHISO's own dependencies (platform
database, migrations). Temporal is not checked: the web tier only
writes to the outbox. It says nothing about managed Odoo instances.
"""

import logging

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.http import HttpRequest, JsonResponse
from django.views.decorators.http import require_GET

from base.audit.redaction import scrub_secrets
from base.http import no_session

logger = logging.getLogger(__name__)


def _check_database() -> None:
    connection.ensure_connection()


_migrations_applied = False  # only a good answer is kept; a pending plan is re-checked


def _check_migrations() -> None:
    global _migrations_applied
    if _migrations_applied:
        return
    executor = MigrationExecutor(connection)
    if executor.migration_plan(executor.loader.graph.leaf_nodes()):
        raise RuntimeError("unapplied migrations")
    _migrations_applied = True


@no_session
@require_GET
def healthz(request: HttpRequest) -> JsonResponse:
    return JsonResponse({"status": "ok"})


@no_session
@require_GET
def readyz(request: HttpRequest) -> JsonResponse:
    results: dict[str, str] = {}
    failing: list[str] = []
    for name, check in (
        ("database", _check_database),
        ("migrations", _check_migrations),
    ):
        if name == "migrations" and "database" in failing:
            continue  # cannot inspect migrations without a database
        try:
            check()
            results[name] = "ok"
        except Exception as exc:
            failing.append(name)
            logger.warning(
                "readiness check %s failed: %s: %s",
                name,
                type(exc).__name__,
                scrub_secrets(str(exc)),
            )
    if failing:
        return JsonResponse({"status": "not_ready", "failing": failing}, status=503)
    return JsonResponse({"status": "ready", "checks": results})
