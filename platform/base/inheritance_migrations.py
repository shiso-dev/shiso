"""The column a module's stored computed field adds to another module's table (decision 0163
point 10, design row D14 a).

Django lets an app change only its own tables. `AddExtensionColumn` lives in the migrations of
the module that declares the field and adds the column to the table of the model it extends;
`ExtendingAutodetector` makes `makemigrations` (and the "not yet reflected" check of `migrate`)
write it there, instead of an `AddField` in the migrations of the model's own app.
"""

from typing import Any

from django.apps import apps
from django.db import models
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.db.migrations import Migration
from django.db.migrations.autodetector import MigrationAutodetector
from django.db.migrations.operations import AddField
from django.db.migrations.operations.base import Operation
from django.db.migrations.state import ProjectState


class AddExtensionColumn(Operation):
    reduces_to_sql = True
    reversible = True

    def __init__(self, model_label: str, name: str, field: "models.Field[Any, Any]") -> None:
        self.model_label, self.name, self.field = model_label, name, field

    def deconstruct(self) -> tuple[str, list[Any], dict[str, Any]]:
        kwargs = {"model_label": self.model_label, "name": self.name, "field": self.field}
        return self.__class__.__qualname__, [], kwargs

    def state_forwards(self, app_label: str, state: ProjectState) -> None:
        app, model = self.model_label.lower().split(".")
        state.add_field(app, model, self.name, self.field.clone(), preserve_default=True)

    def database_forwards(
        self,
        app_label: str,
        schema_editor: BaseDatabaseSchemaEditor,
        from_state: ProjectState,
        to_state: ProjectState,
    ) -> None:
        app, model = self.model_label.lower().split(".")
        to_model = to_state.apps.get_model(app, model)
        if self.allow_migrate_model(schema_editor.connection.alias, to_model):
            schema_editor.add_field(
                from_state.apps.get_model(app, model), to_model._meta.get_field(self.name)
            )

    def database_backwards(
        self,
        app_label: str,
        schema_editor: BaseDatabaseSchemaEditor,
        from_state: ProjectState,
        to_state: ProjectState,
    ) -> None:
        app, model = self.model_label.lower().split(".")
        from_model = from_state.apps.get_model(app, model)
        if self.allow_migrate_model(schema_editor.connection.alias, from_model):
            schema_editor.remove_field(from_model, from_model._meta.get_field(self.name))

    def describe(self) -> str:
        return f"Add column {self.name} to {self.model_label}"

    @property
    def migration_name_fragment(self) -> str:
        return f"{self.model_label.lower().replace('.', '_')}_{self.name}"


class ExtendingAutodetector(MigrationAutodetector):
    """Moves the `AddField` of an extension's column from the model's app to the declaring app."""

    def _detect_changes(self, convert_apps: Any = None, graph: Any = None) -> dict[str, Any]:
        changes: dict[str, Any] = super()._detect_changes(convert_apps, graph)  # type: ignore[misc]
        moved: dict[str, list[tuple[str, Operation]]] = {}
        for label in list(changes):
            for migration in changes[label]:
                kept = []
                for op in migration.operations:
                    target = self._declaring_app(label, op)
                    if target is None:
                        kept.append(op)
                        continue
                    column = AddExtensionColumn(f"{label}.{op.model_name}", op.name, op.field)
                    moved.setdefault(target, []).append((label, column))
                migration.operations = kept
            changes[label] = [m for m in changes[label] if m.operations]
            if not changes[label]:
                del changes[label]
        for target, columns in moved.items():
            created: Any = Migration("auto", target)
            created.operations = [op for _, op in columns]
            created.dependencies = [
                leaf
                for owner in dict.fromkeys(label for label, _ in columns)
                for leaf in (graph.leaf_nodes(owner)[:1] if graph else [])
            ]
            changes.setdefault(target, []).append(created)
        return changes

    @staticmethod
    def _declaring_app(label: str, op: Operation) -> str | None:
        if not isinstance(op, AddField):
            return None
        field = apps.get_model(label, op.model_name)._meta.get_field(op.name)
        return getattr(field, "extension_app", None)
