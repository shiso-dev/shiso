"""The column a module's stored computed field adds to another module's table (decision 0163
point 10, design row D14 a).

Django lets an app change only its own tables. `AddExtensionColumn` lives in the migrations of
the module that declares the field and adds the column to the table of the model it extends;
`ExtendingAutodetector` makes `makemigrations` (and the "not yet reflected" check of `migrate`)
write it there, and not in the migrations of the model's own app. A change or removal of such a
column is written by hand (docs/development.md).
"""

from typing import Any

from django.apps import apps
from django.db import models
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.db.migrations.autodetector import MigrationAutodetector, OperationDependency
from django.db.migrations.operations import (
    AddField,
    AlterField,
    CreateModel,
    RemoveField,
    RenameField,
)
from django.db.migrations.operations.base import Operation
from django.db.migrations.state import ProjectState

from base.inheritance import Extends


class AddExtensionColumn(Operation):
    reduces_to_sql = True
    reversible = True

    def __init__(
        self,
        model_label: str,
        name: str,
        field: "models.Field[Any, Any]",
        preserve_default: bool = True,
    ) -> None:
        self.model_label, self.name, self.field = model_label, name, field
        self.preserve_default = preserve_default

    def deconstruct(self) -> tuple[str, list[Any], dict[str, Any]]:
        kwargs = {"model_label": self.model_label, "name": self.name, "field": self.field}
        if not self.preserve_default:  # as Django's AddField: a default for the old rows only
            kwargs["preserve_default"] = False
        return self.__class__.__qualname__, [], kwargs

    def state_forwards(self, app_label: str, state: ProjectState) -> None:
        app, model = self.model_label.lower().split(".")
        state.add_field(app, model, self.name, self.field.clone(), self.preserve_default)
        column: Any = state.models[app, model].fields[self.name]
        column.extension_app = app_label  # who declares it, as on the field in the code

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
            field: Any = to_model._meta.get_field(self.name)
            if not self.preserve_default:
                field.default = self.field.default
            schema_editor.add_field(from_state.apps.get_model(app, model), field)
            if not self.preserve_default:
                field.default = models.NOT_PROVIDED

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


class WriteByHand(Operation):
    """A change to an extension's column that no operation of Django's can make, in the changes of
    the declaring app: `migrate` notes it, `makemigrations` stops at it and never writes it."""

    def __init__(self, column: str) -> None:
        self.column = column


class ExtendingAutodetector(MigrationAutodetector):
    """Gives each operation on an extension's column to the app that declares it, before Django
    orders, names and chains the migrations; keeps the extension classes out of a new model."""

    def _detect_changes(self, convert_apps: Any = None, graph: Any = None) -> dict[str, Any]:
        if graph:  # an app whose migrations only add columns has no model, but is not new
            self.existing_apps |= {app for app, _ in graph.nodes}
        return super()._detect_changes(convert_apps, graph)  # type: ignore[misc, no-any-return]

    def add_operation(
        self, app_label: str, operation: Any, dependencies: Any = None, beginning: bool = False
    ) -> None:
        columns: list[str] = []
        if isinstance(operation, CreateModel):
            columns = _take_extensions_out(app_label, operation)
        elif isinstance(operation, AddField):
            if target := _declared_now(app_label, operation.model_name, operation.name):
                self._add_column(target, app_label, operation, dependencies or [])
                return
        elif isinstance(operation, (AlterField, RemoveField, RenameField)):
            name = operation.old_name if isinstance(operation, RenameField) else operation.name
            if target := self._declared_before(app_label, operation.model_name, name):
                self._write_by_hand(target, app_label, operation.model_name, name)
                return
        super().add_operation(app_label, operation, dependencies, beginning)
        for name in columns:
            self._generate_added_field(app_label, operation.name_lower, name)  # type: ignore[attr-defined]

    def generate_altered_fields(self) -> None:
        super().generate_altered_fields()
        kept = self.old_field_keys & self.new_field_keys  # type: ignore[attr-defined]
        for app, model, name in sorted(kept - set(self.renamed_fields)):
            before, after = self._declared_before(app, model, name), _declared_now(app, model, name)
            if before != after:  # another module declares it now: Django sees no change
                self._write_by_hand(before or after or app, app, model, name)

    def _add_column(self, target: str, app: str, add: AddField, dependencies: list[Any]) -> None:
        model = add.model_name.lower()
        created: Any = OperationDependency(app, model, None, OperationDependency.Type.CREATE)
        column = AddExtensionColumn(f"{app}.{model}", add.name, add.field, add.preserve_default)
        super().add_operation(target, column, [*dependencies, created])

    def _write_by_hand(self, target: str, app: str, model: str, name: str) -> None:
        super().add_operation(target, WriteByHand(f"{app}.{model.lower()}.{name}"))

    def _declared_before(self, app: str, model: str, name: str) -> str | None:
        """The other app whose migrations added this column, by the migrations."""
        model = model.lower()
        if (app, model) not in self.to_state.models:
            return None  # the model goes, and its columns with it
        old_model = self.renamed_models.get((app, model), model)
        field = self.from_state.models[app, old_model].fields[name]
        declared: str | None = getattr(field, "extension_app", None)
        return declared if declared != app else None


def _declared_now(app: str, model: str, name: str) -> str | None:
    """The other app that declares this column, by the code."""
    field = apps.get_model(app, model)._meta.get_field(name)
    declared: str | None = getattr(field, "extension_app", None)
    return declared if declared != app else None


def _take_extensions_out(app: str, operation: CreateModel) -> list[str]:
    """Leave only what the model's own module wrote; the names of the columns taken out."""
    own_layer = vars(apps.get_model(app, operation.name)).get("_own_layer")
    operation.bases = tuple(
        base
        for base in operation.bases or ()
        if isinstance(base, str) or not (base is own_layer or issubclass(base, Extends))
    )
    columns = [name for name, _ in operation.fields if _declared_now(app, operation.name, name)]
    operation.fields = [(name, f) for name, f in operation.fields if name not in columns]
    return columns
