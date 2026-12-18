"""The list's two JSON response shapes share one explicit, generated contract."""

from typing import Any

from drf_spectacular.utils import PolymorphicProxySerializer, inline_serializer
from rest_framework import serializers


class ListGroupSerializer(serializers.Serializer[Any]):
    value = serializers.JSONField()
    count = serializers.IntegerField(min_value=0)
    domain = serializers.ListField(child=serializers.JSONField(), required=False)

    def get_fields(self) -> dict[str, serializers.Field[Any, Any, Any, Any]]:
        return {**super().get_fields(), "label": serializers.CharField()}


class ListGroupsSerializer(serializers.Serializer[Any]):
    groups = ListGroupSerializer(many=True)
    count = serializers.IntegerField(min_value=0)
    has_more = serializers.BooleanField()


def grouped_response(serializer: Any, name: str) -> PolymorphicProxySerializer:
    return PolymorphicProxySerializer(
        component_name=f"{name}ListResponse",
        serializers=[
            inline_serializer(
                name=f"{name}Page",
                fields={
                    "count": serializers.IntegerField(min_value=0),
                    "next": serializers.URLField(allow_null=True),
                    "previous": serializers.URLField(allow_null=True),
                    "results": serializer(many=True),
                },
            ),
            ListGroupsSerializer,
        ],
        resource_type_field_name=None,
        many=False,
    )
