"""Roles as records: the engine's role list and form, where an administrator sets the levels."""

from typing import Any

from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from base.accounts import action_reasons, level_sets, role_levels
from base.accounts.action_serializers import ActionSerializer, actions
from base.accounts.level_sets import choices
from base.accounts.models import ADMINISTRATOR, Role


class LevelField(serializers.ChoiceField):
    def __init__(self, capability: str) -> None:
        super().__init__(choices=choices(capability), required=False)
        self.choice_descriptions = {
            level: level_sets.level_help(capability, level) for level, _ in choices(capability)
        }

    def get_attribute(self, instance: Role) -> str | None:
        return role_levels.read_levels(instance).get(self.field_name or "")


class LevelLabelField(serializers.CharField):
    def __init__(self) -> None:
        super().__init__(read_only=True)

    def get_attribute(self, instance: Role) -> str:
        level = role_levels.read_levels(instance).get((self.field_name or "")[: -len("_label")], "")
        return str(level_sets.LEVEL_LABELS.get(level, level))


class RoleSettingsSerializer(ActionSerializer[Role]):
    """Every capability of the role, as `<capability>` and `<capability>_label`, from LEVELS."""

    class Meta:
        model = Role
        fields = ["id", "key", "name", "actions"]
        read_only_fields = ["id", "key", "name"]

    def get_fields(self) -> dict[str, Any]:
        fields = super().get_fields()
        for capability in role_levels.LEVELS:
            fields[capability] = LevelField(capability)
            fields[f"{capability}_label"] = LevelLabelField()
        return fields

    def get_actions(self, obj: Role) -> dict[str, dict[str, Any]]:
        fixed = action_reasons.ADMINISTRATOR_ROLE_FIXED if obj.key == ADMINISTRATOR else None
        return actions(edit=fixed)

    def update(self, instance: Role, validated_data: dict[str, Any]) -> Role:
        if not validated_data:  # nothing was changed
            return instance
        levels = dict(validated_data)
        try:
            role_levels.change_levels(self.context["request"].user, instance, levels)
        except DjangoValidationError as error:
            raise ValidationError(error.message_dict) from error
        return instance
