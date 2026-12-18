"""The Settings screen's model API: administrators read and change a value."""

from typing import Any, cast

from rest_framework import serializers

from base.accounts.action_serializers import ActionSerializer
from base.configuration import services
from base.configuration.models import Setting
from base.view_engine.model_api import ModelAPI, model_viewset


class SettingListSerializer(ActionSerializer[Setting]):
    class Meta:
        model = Setting
        fields = ["id", "key", "label", "type", "current", "actions"]
        read_only_fields = fields

    current = serializers.SerializerMethodField()

    def get_current(self, obj: Setting) -> str:
        return obj.default if obj.value is None else obj.value


class SettingSerializer(SettingListSerializer):
    # `value` is the only writable field; empty text is a valid value, so it is never "unset" here.
    value = serializers.CharField(allow_blank=True, max_length=500)

    class Meta(SettingListSerializer.Meta):
        fields = [*SettingListSerializer.Meta.fields, "default", "minimum", "maximum", "value"]
        read_only_fields = [f for f in fields if f != "value"]

    def validate_value(self, value: str) -> str:
        row = cast(Setting, self.instance)
        try:
            row.parse(row.type, row.minimum, row.maximum, value)
        except ValueError as exc:
            raise serializers.ValidationError(f"The value {exc}.") from None
        return value

    def update(self, instance: Setting, validated_data: dict[str, Any]) -> Setting:
        return services.change(self.context["request"].user, instance, validated_data["value"])


# Who may read and who may write is `security/ir.model.access.csv`; settings are declared in data,
# never created or deleted here.
SETTING_API = ModelAPI(
    model="configuration.Setting",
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
