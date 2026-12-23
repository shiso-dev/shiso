"""The shared parts of every prune (decision 0178, R4, MW-09): `manage.py prune <name>` runs
them (`base/audit/management/commands/prune.py`).

Deleting goes through `delete_in_batches` and the audit row through `record`, so a large first run
neither holds a long lock nor loses its progress, and every run that removed something leaves one
system-actor `retention.*` row.

Rows the runtime role may not delete (append-only tables) go through the database connection
`prune`, the role `shiso_prune`, when its password is set (decision 0182 point 3); the database
refuses it a row inside its keep period. Reads and every other write stay on `default`.
"""

from collections.abc import Callable
from typing import Any

from django.conf import settings
from django.core.management.base import CommandError
from django.db import connections, models, transaction

from base.accounts.services import system_actor
from base.audit import services as audit

BATCH_SIZE = 1000
# The lowest keep period of what people did: their audit events (decision 0181 point 16) and
# finished operations (0228). The settings' floors and the rules in the database are this number,
# which their migrations hold as a literal: to change it, write a new migration for them as well.
KEEP_AT_LEAST_DAYS = 365


def delete_db() -> str:
    """The connection that removes what the runtime role may not."""
    return "prune" if "prune" in settings.DATABASES else "default"


def require_privilege(name: str, privilege: str) -> None:
    """Refuse before touching anything when the database role may not `privilege` the table or
    function `name` (the runtime role may not delete from append-only tables)."""
    check = "has_function_privilege" if privilege == "EXECUTE" else "has_table_privilege"
    with connections[delete_db()].cursor() as cursor:
        cursor.execute(f"SELECT current_user, {check}(%s, %s)", [name, privilege])
        user, allowed = cursor.fetchone()
    if not allowed:
        raise CommandError(
            f"Database role {user} may not {privilege.lower()} {name} (append-only for the "
            "runtime role). Set SHISO_PRUNE_DB_PASSWORD, the password of the role shiso_prune."
        )


def in_batches(
    rows: models.QuerySet[Any],
    batch_size: int,
    act: Callable[[list[Any]], int],
    using: str = "default",
) -> int:
    """Run `act(ids)` on `batch_size` rows of `rows` at a time, one transaction each (on `using`,
    the connection that removes them), until none is left; `act` must take its rows out of
    `rows`. Returns the sum of what `act` returned."""
    total = 0
    while True:
        with transaction.atomic(using=using):
            ids = list(rows.order_by("pk").values_list("pk", flat=True)[:batch_size])
            if not ids:
                return total
            total += act(ids)


def delete_protected(rows: models.QuerySet[Any]) -> int:
    """One DELETE statement on `delete_db()`: no cascade, no collector (its foreign keys are all
    PROTECT, and the database holds them)."""
    using = delete_db()
    return int(rows.using(using)._raw_delete(using) or 0)  # None for an empty `__in`


def delete_in_batches(rows: models.QuerySet[Any], batch_size: int, protected: bool = False) -> int:
    """`protected`: the rows of an append-only table."""
    manager = rows.model._default_manager
    if protected:
        return in_batches(
            rows,
            batch_size,
            lambda ids: delete_protected(manager.filter(pk__in=ids)),
            using=delete_db(),
        )
    return in_batches(rows, batch_size, lambda ids: manager.filter(pk__in=ids).delete()[0])


def record(action: str, label: str, detail: dict[str, Any]) -> None:
    """The one audit row of a prune run, by the system actor, written after the deletion so the
    record of it is not itself deleted."""
    audit.record(system_actor(), action, (label, "prune"), detail=detail)
