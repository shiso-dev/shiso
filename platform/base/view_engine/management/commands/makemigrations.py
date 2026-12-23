"""`makemigrations` that writes an extension's column into the module that declares it."""

from typing import Any

from django.apps import apps
from django.core.management.base import CommandError
from django.core.management.commands.makemigrations import Command as Base

from base.inheritance_migrations import ExtendingAutodetector, WriteByHand


def _stop_at_changes_by_hand(changes: dict[str, Any]) -> None:
    columns = {
        f"  {op.column}, declared by the module {apps.get_app_config(app).name.split('.')[0]}"
        f" (migrations of the app {app})"
        for app, migrations in changes.items()
        for migration in migrations
        for op in migration.operations
        if isinstance(op, WriteByHand)
    }
    if columns:
        raise CommandError(
            "A stored extension field was changed, renamed or removed:\n"
            + "\n".join(sorted(columns))
            + "\nNothing was written. Write this migration by hand, in the module that declares "
            'the column (docs/development.md, "Changing a stored extension field").'
        )


class Command(Base):
    autodetector = ExtendingAutodetector

    def write_migration_files(self, changes: dict[str, Any], *args: Any) -> None:
        _stop_at_changes_by_hand(changes)
        super().write_migration_files(changes, *args)

    def write_to_last_migration_files(self, changes: dict[str, Any]) -> None:  # `--update`
        _stop_at_changes_by_hand(changes)
        super().write_to_last_migration_files(changes)
