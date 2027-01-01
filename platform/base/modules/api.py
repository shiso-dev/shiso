"""The Modules screen's model API: administrators read and ask for a change.

Install, Disable, Delete and Cancel only record the wanted state (`services.py`); the apply step
comes later. Otherwise a module row only changes when `migrate` finds the modules again
(`sync.py`).
"""

import re
from collections.abc import Sequence
from typing import Any

from django.apps import apps
from django.conf import settings
from django.urls import reverse
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from rest_framework.request import Request

from base.accounts.action_serializers import ActionSerializer, actions
from base.http import Controller
from base.modules import plan, services
from base.modules.changes import Change, module_changes
from base.modules.models import Module
from base.modules.sync import DESCRIPTION
from base.view_engine.model_api import ModelAction, ModelAPI, model_viewset

ICON = "icon.svg"
NOT_FOUND = "Not found"
OTHER_SECURITY = "Other changes"


def _controllers(name: str) -> list[type[Controller]]:
    found: list[type[Controller]] = []
    pending = [Controller]
    while pending:
        for cls in pending.pop().__subclasses__():
            pending.append(cls)
            if cls.__module__.split(".")[0] == name:
                found.append(cls)
    return found


def _label(name: str) -> str:
    """A class name in words: `SignIn` is "Sign in"."""
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name).capitalize()


def changes_of(name: str) -> dict[str, list[dict[str, str]]]:
    """What the module has today: its models, menus and controllers, from the loaded code, each as
    `{label, name}` (the technical name beside the words people read)."""
    from base.view_engine import xml_views

    found = next((m for m in settings.SHISO_MODULES if m.name == name), None)
    if found is None:
        return {"models": [], "menus": [], "controllers": []}
    prefix = f"{name}."
    groups = xml_views.load().groups
    # One line per label: a group and its own item share theirs, and the item (last) is kept.
    by_label = {
        label: key
        for key, label in [
            *((g.key, g.label) for g in groups),
            *((i.key, i.label) for g in groups for i in g.items),
        ]
        if key.startswith(prefix)
    }
    menus = {key: label for label, key in by_label.items()}
    models = {
        model._meta.label: str(model._meta.verbose_name).capitalize()
        for app in apps.get_app_configs()
        if app.name in found.apps
        for model in app.get_models()
    }
    controllers = {cls.__name__: _label(cls.__name__) for cls in _controllers(name)}
    return {
        key: [{"label": label, "name": n} for n, label in sorted(pairs.items())]
        for key, pairs in (("models", models), ("menus", menus), ("controllers", controllers))
    }


def _rows(changes: Sequence[Change], security: bool) -> list[dict[str, str]]:
    """One row per change. A security row is the permission's label and its group (a change that
    is no permission is in the group `OTHER_SECURITY`); the chips of the Modules form group them."""

    def words(c: Change) -> str:
        detail = ", ".join(c.detail)
        return c.label or (c.text if detail in c.text else f"{c.text} ({detail})")

    return [
        {
            "change": words(c),
            **({"group": c.group or OTHER_SECURITY} if security else {}),
        }
        for c in changes
        if c.security is security
    ]


class ChangeRowSerializer(serializers.Serializer[Any]):
    # the column head; "Change" would repeat the tab above it
    change = serializers.CharField(label="Effect")


class SecurityRowSerializer(ChangeRowSerializer):
    group = serializers.CharField()


class NamedLabelSerializer(serializers.Serializer[Any]):
    label = serializers.CharField()  # type: ignore[assignment]  # the wire key is `label`
    name = serializers.CharField()


class TableCountSerializer(serializers.Serializer[Any]):
    table = serializers.CharField()
    rows = serializers.IntegerField()


class ModuleListSerializer(ActionSerializer[Module]):
    # Plain text, so the schema does not repeat the state choices as a second enum named "state".
    state = serializers.CharField(read_only=True)
    state_label = serializers.SerializerMethodField()
    origin = serializers.SerializerMethodField()

    class Meta:
        model = Module
        fields = [
            "id", "name", "version", "summary", "author", "license", "state", "state_label",
            "is_core", "origin", "is_found", "actions",
        ]  # fmt: skip
        read_only_fields = fields

    def get_state_label(self, obj: Module) -> str:
        return obj.get_state_display() if obj.is_found else NOT_FOUND

    def get_origin(self, obj: Module) -> str:
        return "Core" if obj.is_core else "Add-on"


class ModuleSerializer(ModuleListSerializer):
    depends = serializers.SerializerMethodField()
    description_url = serializers.SerializerMethodField()
    icon_url = serializers.SerializerMethodField()
    models = NamedLabelSerializer(many=True, read_only=True)
    menus = NamedLabelSerializer(many=True, read_only=True)
    controllers = NamedLabelSerializer(many=True, read_only=True)
    # Real nested lists (the form shows them as a table); `to_representation` fills them, because
    # the rows come from the module's files, not from an attribute of the row.
    changes = ChangeRowSerializer(many=True, read_only=True)
    security_changes = SecurityRowSerializer(many=True, read_only=True)
    # Install sends it back: it holds only for the files whose requests were shown
    files_digest = serializers.CharField(read_only=True)

    install_plan = serializers.SerializerMethodField()
    dependants = serializers.SerializerMethodField()
    delete_plan = serializers.SerializerMethodField()

    class Meta(ModuleListSerializer.Meta):
        fields = [
            *ModuleListSerializer.Meta.fields, "depends", "description_url", "icon_url", "models",
            "menus", "controllers", "changes", "security_changes", "files_digest", "install_plan",
            "dependants", "delete_plan",
        ]  # fmt: skip
        read_only_fields = fields

    # The detail form is the one place the buttons and the plan show (a list row has no actions).
    def get_actions(self, obj: Module) -> dict[str, dict[str, Any]]:
        return actions(**plan.offered_actions(obj))

    @extend_schema_field(serializers.ListField(child=serializers.CharField()))
    def get_install_plan(self, obj: Module) -> list[str]:
        return plan.install_plan(obj)[0] if plan.offered(obj, "install") else []

    @extend_schema_field(serializers.ListField(child=serializers.CharField()))
    def get_dependants(self, obj: Module) -> list[str]:
        return plan.dependants(obj)

    @extend_schema_field(TableCountSerializer(many=True))
    def get_delete_plan(self, obj: Module) -> list[dict[str, Any]]:
        shown = obj.state == Module.State.INSTALLED or obj.delete_data
        return plan.delete_plan(obj.name) if shown and not obj.is_core else []

    def get_depends(self, obj: Module) -> str:
        return ", ".join(obj.depends)

    def get_description_url(self, obj: Module) -> str:
        return reverse("api-module-description", args=[obj.name])

    def get_icon_url(self, obj: Module) -> str:
        """The module's `icon.svg`, served beside its description page; blank without one."""
        found = next((m for m in settings.SHISO_FOUND_MODULES if m.name == obj.name), None)
        if found is None or not (found.path / DESCRIPTION).with_name(ICON).is_file():
            return ""
        return reverse("api-module-description-file", args=[obj.name, ICON])

    def to_representation(self, instance: Module) -> dict[str, Any]:
        data: dict[str, Any] = super().to_representation(instance)
        # a module that is here, or whose folder is gone, asks for nothing
        waits = instance.is_found and instance.state not in (
            Module.State.INSTALLED,
            Module.State.TO_UNINSTALL,
        )
        asked = plan.asked(instance) if waits else {}
        found = asked[instance.name].changes if waits else self._found(instance)
        data.update(changes_of(instance.name))
        for key, security in (("changes", False), ("security_changes", True)):
            data[key] = _rows(found, security) + [
                {**row, "change": f"{row['change']} (from {name})"}  # installed with this one
                for name, disk in asked.items()
                if name != instance.name
                for row in _rows(disk.changes, security)
            ]
        data["files_digest"] = plan.files_digest(asked) if asked else ""
        return data

    def _found(self, obj: Module) -> Sequence[Change]:
        found = next((m for m in settings.SHISO_MODULES if m.name == obj.name), None)
        return module_changes(found) if found else []


class InstallArguments(serializers.Serializer[Any]):
    files_digest = serializers.CharField(max_length=64)


class DeleteArguments(serializers.Serializer[Any]):
    name = serializers.CharField(max_length=100, trim_whitespace=False)


def _refusal(verb: str) -> Any:
    return lambda ctx, row: plan.refusal(row, verb)


def run_install(request: Request, row: Module, data: dict[str, Any]) -> dict[str, Any]:
    services.request_install(request.user, row, data["files_digest"])  # type: ignore[arg-type]
    return _fresh(request, row)


def run_disable(request: Request, row: Module, data: dict[str, Any]) -> dict[str, Any]:
    services.request_leave(request.user, row, delete_data=False)  # type: ignore[arg-type]
    return _fresh(request, row)


def run_delete_data(request: Request, row: Module, data: dict[str, Any]) -> dict[str, Any]:
    # Typing the name is the confirmation of an irreversible step.
    if data["name"] != row.name:
        raise serializers.ValidationError({"name": "Type the module's name exactly to delete it."})
    services.request_leave(request.user, row, delete_data=True)  # type: ignore[arg-type]
    return _fresh(request, row)


def run_cancel_change(request: Request, row: Module, data: dict[str, Any]) -> dict[str, Any]:
    services.cancel_change(request.user, row)  # type: ignore[arg-type]
    return _fresh(request, row)


def _fresh(request: Request, row: Module) -> dict[str, Any]:
    row.refresh_from_db()
    return dict(ModuleSerializer(row, context={"request": request}).data)


# Who may read and who may request a change is `security/ir.model.access.csv` (the `write` row
# gates the actions; PATCH and DELETE stay closed by `read_only`); there is no scope rule.
MODULE_API = ModelAPI(
    model="modules.Module",
    no_new="A module appears here when its files are part of this installation.",
    read_only=True,
    actions=(
        ModelAction(
            key="install",
            check=_refusal("install"),
            run=run_install,
            arguments=InstallArguments,
        ),
        ModelAction(key="disable", check=_refusal("disable"), run=run_disable),
        ModelAction(
            key="delete_data",
            check=_refusal("delete_data"),
            run=run_delete_data,
            arguments=DeleteArguments,
        ),
        ModelAction(key="cancel_change", check=_refusal("cancel_change"), run=run_cancel_change),
    ),
    list_serializer=ModuleListSerializer,
    detail_serializer=ModuleSerializer,
    grouped=False,
    ordering=("name",),
    ordering_fields=("id", "name", "state", "is_core"),
    filter_text={"state": "state"},
    search_fields=("name", "summary", "version", "author"),
)
ModuleViewSet = model_viewset(MODULE_API)
