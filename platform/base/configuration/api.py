"""The Settings screen's model API: administrators read and change a value."""

from typing import Any, cast

from rest_framework import serializers

from base.accounts.action_serializers import ActionSerializer, actions
from base.configuration import services
from base.configuration.models import Setting
from base.configuration.models.setting import (
    BOOL,
    CHOICE,
    FALSE_WORDS,
    INT,
    TIME,
    TRUE_WORDS,
)
from base.view_engine.model_api import ModelAPI, model_viewset


def words(setting: Setting, raw: str) -> str:
    """`raw` as the screen says it: Yes or No, the label of a choice, or the word a setting has
    for 0. A broken value reads as stored, so it can be seen and repaired."""
    if setting.zero_word and raw == "0":
        return setting.zero_word
    if setting.type == BOOL:
        yes_no = {**dict.fromkeys(TRUE_WORDS, "Yes"), **dict.fromkeys(FALSE_WORDS, "No")}
        return yes_no.get(raw.lower(), raw)
    return dict(setting.choices).get(raw, raw) if setting.type == CHOICE else raw


def value_input(setting: Setting) -> dict[str, Any]:
    """What the input of a value differs in by the setting's type; the value stays text."""
    choices = [{"value": value, "label": label} for value, label in setting.choices]
    inputs: dict[str, dict[str, Any]] = {
        BOOL: {"type": "checkbox", "required": False},
        INT: {"type": "text", "inputmode": "numeric"},
        CHOICE: {"type": "select", "choices": choices},
        TIME: {"type": "time"},
    }
    return inputs.get(setting.type, {})


class SettingListSerializer(ActionSerializer[Setting]):
    class Meta:
        model = Setting
        fields = ["id", "key", "label", "help", "type", "current", "actions"]
        read_only_fields = fields

    current = serializers.SerializerMethodField()

    def get_current(self, obj: Setting) -> str:
        return words(obj, obj.current)

    def get_actions(self, obj: Setting) -> dict[str, dict[str, Any]]:
        return actions(edit=SETTING_API.edit(self.authority, obj))


class SettingSerializer(SettingListSerializer):
    # `value` is the only writable field; empty text is a valid value, so it is never "unset" here.
    value = serializers.CharField(allow_blank=True, max_length=500)
    warning_level = serializers.CharField(read_only=True)
    warning = serializers.SerializerMethodField()
    default_text = serializers.SerializerMethodField()
    value_input = serializers.SerializerMethodField()

    class Meta(SettingListSerializer.Meta):
        fields = [
            *SettingListSerializer.Meta.fields,
            "default",
            "default_text",
            "value_input",
            "minimum",
            "maximum",
            "sensitive",
            "warning_level",
            "warning",
            "value",
        ]
        read_only_fields = [f for f in fields if f != "value"]

    def get_warning(self, obj: Setting) -> str:
        return services.warning(obj)

    def get_default_text(self, obj: Setting) -> str:
        return words(obj, obj.default)

    def get_value_input(self, obj: Setting) -> dict[str, Any]:
        return value_input(obj)

    def to_representation(self, instance: Setting) -> dict[str, Any]:
        # The form shows the value in use; the stored column is empty until somebody changes it.
        return {**super().to_representation(instance), "value": instance.current}

    def validate_value(self, value: str) -> str:
        row = cast(Setting, self.instance)
        try:
            services.check(row, value)
        except ValueError as exc:
            raise serializers.ValidationError(f"The value {exc}.") from None
        return value

    def update(self, instance: Setting, validated_data: dict[str, Any]) -> Setting:
        if "value" not in validated_data:  # nothing was changed
            return instance
        return services.change(self.context["request"].user, instance, validated_data["value"])


# Who may read and who may write is `security/ir.model.access.csv`; settings are declared in data,
# never created or deleted here.
SETTING_API = ModelAPI(
    model="configuration.Setting",
    no_new="Settings come with SHISO and its modules. Open one to change its value.",
    # A setting with a section stands on the tab of its subject, and only there.
    prepare=lambda queryset, ctx, action: queryset.filter(section=""),
    edit=lambda ctx, obj: None,
    patch_only=True,
    creates=False,
    list_serializer=SettingListSerializer,
    detail_serializer=SettingSerializer,
    grouped=False,
    ordering=("key",),
    ordering_fields=("id", "key", "label"),
    search_fields=("key", "label"),
)

SettingViewSet = model_viewset(SETTING_API)
