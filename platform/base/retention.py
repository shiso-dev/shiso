"""Shared by the prune commands of decision 0170 that delete or update append-only rows."""

from django.core.management.base import CommandError
from django.db import connection


def require_privilege(table: str, privilege: str, script: str) -> None:
    """Refuse before touching anything when the database role may not `privilege` the table (the
    runtime role may not delete or update append-only tables; the schema owner may)."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_user, has_table_privilege(%s, %s)", [table, privilege])
        user, allowed = cursor.fetchone()
    if not allowed:
        raise CommandError(
            f"Database role {user} may not {privilege.lower()} {table} (append-only for the "
            f"runtime role). Run it as the schema owner: {script}."
        )
