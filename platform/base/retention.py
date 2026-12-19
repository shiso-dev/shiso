"""The one shape of every prune command (decision 0178, R4, MW-09).

A prune command subclasses `PruneCommand`: it takes `--dry-run` and `--batch-size`, `--days` when
it has an age (its default is the setting named by `days_setting`), checks its database privileges
one way and prints one summary line. Deleting goes through `in_batches` and the audit row through
`record`, so a large first run neither holds a long lock nor loses its progress, and every run that
removed something leaves one system-actor `retention.*` row.
"""

from collections import Counter
from collections.abc import Callable, Sequence
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import connection, models, transaction

from base.accounts.services import system_actor
from base.audit import services as audit

BATCH_SIZE = 1000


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


def in_batches(rows: models.QuerySet[Any], batch_size: int, act: Callable[[list[Any]], int]) -> int:
    """Run `act(ids)` on `batch_size` rows of `rows` at a time, one transaction each, until none
    is left; `act` must take its rows out of `rows`. Returns the sum of what `act` returned."""
    total = 0
    while True:
        with transaction.atomic():
            ids = list(rows.order_by("pk").values_list("pk", flat=True)[:batch_size])
            if not ids:
                return total
            total += act(ids)


def delete_in_batches(rows: models.QuerySet[Any], batch_size: int) -> int:
    model = rows.model
    return in_batches(
        rows, batch_size, lambda ids: model._default_manager.filter(pk__in=ids).delete()[0]
    )


def record(action: str, label: str, detail: dict[str, Any]) -> None:
    """The one audit row of a prune run, by the system actor, written after the deletion so the
    record of it is not itself deleted."""
    audit.record(system_actor(), action, (label, "prune"), detail=detail)


class PruneCommand(BaseCommand):
    """Subclasses set the class attributes and write `prune`."""

    takes_days = False  # the command has an age: `--days`, by default `default_days()`
    privileges: Sequence[tuple[str, str]] = ()  # (table, privilege) the runtime role may lack
    script = ""  # the wrapper that runs it as the schema owner, named when the role lacks one
    noun = "rows"  # what `prune` counts, when it returns a number
    verbs = ("deleted", "would delete")

    def add_arguments(self, parser: CommandParser) -> None:
        if self.takes_days:
            parser.add_argument("--days", type=int, default=None, help="default: its setting")
        parser.add_argument("--batch-size", type=int, default=BATCH_SIZE)
        parser.add_argument("--dry-run", action="store_true", help="only count what would go")

    def default_days(self) -> int:
        """The setting that holds the age, read with `settings_value`."""
        raise NotImplementedError

    def prune(self, *, days: int, batch_size: int, dry_run: bool) -> int | Counter[str]:
        raise NotImplementedError

    def handle(self, *args: Any, **options: Any) -> None:
        days = 0
        if self.takes_days:
            days = options["days"]
            if days is None:
                days = self.default_days()
            if days < 1:
                raise CommandError("--days must be at least 1.")
        if options["batch_size"] < 1:
            raise CommandError("--batch-size must be at least 1.")
        if not options["dry_run"]:
            for table, privilege in self.privileges:
                require_privilege(table, privilege, self.script)
        counts = self.prune(days=days, batch_size=options["batch_size"], dry_run=options["dry_run"])
        if not isinstance(counts, Counter):
            counts = Counter({self.noun: counts})
        verb = self.verbs[options["dry_run"]]
        detail = ", ".join(f"{n} {name}" for name, n in sorted(counts.items())) or "nothing"
        age = f" (older than {days} days)" if self.takes_days else ""
        self.stdout.write(f"{verb}{age}: {detail}")
