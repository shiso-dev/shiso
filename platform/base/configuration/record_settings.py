"""The settings as fields of an API: of one record, or of a section for everybody. Both have one
field for each value: `backup.keep_days` is `backup__keep_days`, and by environment type
`backup__keep_daily__production`. A field holds the text that is stored here, or null; null or ""
puts back what counts without it, which `inherited_settings` names."""

from collections.abc import Callable
from functools import cached_property
from typing import Any, NamedTuple, cast

from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from rest_framework.exceptions import NotFound

from base.accounts.action_serializers import ActionSerializer
from base.configurable import configurable_models
from base.configuration import declarations, services, values
from base.configuration.models import Setting

INHERITED = {
    "type": "object",
    "additionalProperties": {
        "type": "object",
        "properties": {
            "value": {"type": "string", "nullable": True, "description": "null: unknown."},
            "source": {
                "type": "object",
                "nullable": True,
                "description": "The record it stands on; null: it counts for everybody.",
                "properties": {
                    "level": {"type": "string"},
                    "id": {"type": "string"},
                    "name": {"type": "string"},
                },
                "required": ["level", "id", "name"],
            },
            "problem": {
                "type": "string",
                "description": "Why the stored own value is impossible now; absent when it is not.",
            },
        },
        "required": ["value", "source"],
    },
}


class Name(NamedTuple):
    key: str
    environment_type: str  # "" for a setting that does not differ by type


def field_name(key: str, environment_type: str = "") -> str:
    return "__".join([*key.split("."), *([environment_type] if environment_type else [])])


def field_names(wanted: Callable[[Setting], bool]) -> dict[str, Name]:
    """The field names of the declared settings that are `wanted`, in the order of their keys."""
    return {
        field_name(key, kind): Name(key, kind)
        for key, setting in sorted(declarations.installed().items())
        if wanted(setting)
        for kind in setting.environment_types or [""]
    }


class SettingField(serializers.CharField):
    """One value as it is stored, a text; so one that cannot be read is shown and put right."""

    parent: "SettingFields"

    def __init__(self, name: Name) -> None:
        super().__init__(required=False, allow_null=True, allow_blank=True, max_length=500)
        self.setting = name
        self.validators.append(Possible())

    def get_attribute(self, instance: Any) -> str | None:
        return self.parent.explained(instance, self.setting).own


class Possible:
    """Refuses a value that is impossible for the setting, on the record the form is of."""

    requires_context = True

    def __call__(self, value: str, field: Any) -> None:
        setting = Setting.objects.get(key=field.setting.key)
        try:
            services.check(setting, value, field.parent.record)
        except ValueError as exc:
            raise serializers.ValidationError(f"The value {exc}.") from None


class SettingFields(serializers.Serializer[Any]):
    """What a record and a section have in common."""

    record: Any = None  # the record the values stand on; None: they count for everybody

    @cached_property
    def names(self) -> dict[str, Name]:
        raise NotImplementedError

    def explained(self, instance: Any, name: Name) -> values.Explained:
        raise NotImplementedError

    def get_fields(self) -> dict[str, Any]:
        fields = dict(super().get_fields())
        if self.names:
            fields.update({name: SettingField(which) for name, which in self.names.items()})
            fields["inherited_settings"] = InheritedField()
        return fields

    def get_inherited_settings(self, instance: Any) -> dict[str, dict[str, Any]]:
        """What counts where a field is empty, and the record it stands on."""
        models = {model.settings_level: model for model in configurable_models()}
        shown: dict[values.Place, dict[str, str]] = {}
        found = {}
        for name, which in self.names.items():
            _, inherited, source = self.explained(instance, which)
            if source and source not in shown:
                level, pk = source
                above = models[level]._base_manager.get(pk=pk)
                shown[source] = {"level": level, "id": pk, "name": above.name}
            found[name] = {"value": inherited, "source": shown[source] if source else None}
        return found


@extend_schema_field(INHERITED)
class InheritedField(serializers.SerializerMethodField):
    pass


class RecordSettings(SettingFields, ActionSerializer[Any]):
    """Goes before the serializer of a record's own page. For anybody but an administrator the
    fields do not exist, so nothing names them and saving one is refused as any unknown field is.
    Never give it to a list: its rows, search and export are read by more people."""

    own_settings: dict[str, str | None]

    @property
    def record(self) -> Any:
        return self.instance

    @cached_property
    def names(self) -> dict[str, Name]:
        request = self.context.get("request")
        described = getattr(self.context.get("view"), "swagger_fake_view", False)
        # Without a request nobody asks: the description of the API and the checks at start.
        if request is not None and not described and not self.authority.is_administrator:
            return {}
        level = cast(Any, self).Meta.model.settings_level
        return field_names(lambda setting: level in setting.levels)

    def explained(self, instance: Any, name: Name) -> values.Explained:
        return values.explain(name.key, instance, name.environment_type, for_page=True)

    def get_inherited_settings(self, instance: Any) -> dict[str, dict[str, Any]]:
        """And why an own value cannot be used, where a later limit leaves it outside."""
        found = super().get_inherited_settings(instance)
        for name, which in self.names.items():
            own = self.explained(instance, which).own
            if own is None:
                continue
            try:
                services.check(Setting.objects.get(key=which.key), own, instance)
            except ValueError as exc:
                found[name]["problem"] = f"The value {exc}."
        return found

    def refuse_new(self, data: Any) -> None:
        """A record that is not saved yet has no settings."""
        if sent := [name for name in self.names if isinstance(data, dict) and name in data]:
            level = cast(Any, self).Meta.model.settings_level
            raise serializers.ValidationError({name: [f"Save the {level} first."] for name in sent})

    def to_internal_value(self, data: Any) -> Any:
        if self.instance is None:
            self.refuse_new(data)
        return super().to_internal_value(data)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """Takes the settings out: the record is saved, and audited, without them."""
        attrs = super().validate(attrs)
        self.own_settings = {name: attrs.pop(name) for name in self.names if name in attrs}
        return attrs

    def update(self, instance: Any, validated_data: dict[str, Any]) -> Any:
        if not self.own_settings:
            return super().update(instance, validated_data)
        with transaction.atomic():
            self.lock(instance)  # first, or saving would bring a record back that is just deleted
            if validated_data:
                instance = super().update(instance, validated_data)
            self.save_settings(instance)
        return instance

    @staticmethod
    def lock(instance: Any) -> None:
        try:
            services.lock(instance)
        except ObjectDoesNotExist:
            raise NotFound from None

    def save_settings(self, record: Any) -> None:
        """After the record itself: a value may be for the type it has only now. Call it in the
        transaction that saves the record."""
        user = self.context["request"].user
        for name, raw in self.own_settings.items():
            key, kind = self.names[name]
            try:
                services.change_own(user, Setting.objects.get(key=key), record, raw, kind)
            except ValueError as exc:
                raise serializers.ValidationError({name: [f"The value {exc}."]}) from None
