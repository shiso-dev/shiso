"""The Settings screen's model API: administrators read and change a value."""

from typing import Any, cast

from rest_framework import serializers

from base.accounts.action_serializers import ActionSerializer, actions
from base.configuration import services
from base.configuration.models import Setting
from base.configuration.models.setting import BOOL, FALSE_WORDS, TRUE_WORDS
from base.view_engine.model_api import ModelAPI, model_viewset


class SettingListSerializer(ActionSerializer[Setting]):
    class Meta:
        model = Setting
        fields = ["id", "key", "label", "type", "current", "actions"]
        read_only_fields = fields

    current = serializers.SerializerMethodField()

    def get_current(self, obj: Setting) -> str:
        # Words for a yes/no value; a broken one reads as stored, so it can be seen and repaired.
        words = {**dict.fromkeys(TRUE_WORDS, "Yes"), **dict.fromkeys(FALSE_WORDS, "No")}
        return words.get(obj.current.lower(), obj.current) if obj.type == BOOL else obj.current

    def get_actions(self, obj: Setting) -> dict[str, dict[str, Any]]:
        return actions(edit=SETTING_API.edit(self.authority, obj))


class SettingSerializer(SettingListSerializer):
    # `value` is the only writable field; empty text is a valid value, so it is never "unset" here.
    value = serializers.CharField(allow_blank=True, max_length=500)
    warning_level = serializers.CharField(read_only=True)
    warning = serializers.SerializerMethodField()

    class Meta(SettingListSerializer.Meta):
        fields = [
            *SettingListSerializer.Meta.fields,
            "help",
            "default",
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
        return services.change(self.context["request"].user, instance, validated_data["value"])


# Who may read and who may write is `security/ir.model.access.csv`; settings are declared in data,
# never created or deleted here.
SETTING_API = ModelAPI(
    model="configuration.Setting",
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
