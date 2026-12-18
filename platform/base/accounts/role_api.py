"""Audited administrator edits of host discovery and inventory adoption levels."""

from typing import Any

from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from base.accounts import role_levels
from base.accounts.api import IsAdministrator
from base.accounts.models import Role


class RoleQuerySerializer(serializers.Serializer[Any]):
    role = serializers.SlugRelatedField(slug_field="key", queryset=Role.objects.all())


class RoleLevelsChangeSerializer(RoleQuerySerializer):
    levels = serializers.DictField(child=serializers.CharField())

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        if set(self.initial_data) - {"role", "levels"}:
            raise serializers.ValidationError("Unsupported permission fields.")
        return attrs


class RoleLevelsSerializer(serializers.Serializer[Any]):
    role = serializers.CharField()
    levels = serializers.DictField(child=serializers.CharField())


class RoleCapabilityLevelsView(APIView):
    permission_classes = [IsAdministrator]

    @extend_schema(parameters=[RoleQuerySerializer], responses=RoleLevelsSerializer)
    def get(self, request: Request) -> Response:
        query = RoleQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        role = query.validated_data["role"]
        return Response({"role": role.key, "levels": role_levels.read_levels(role)})

    @extend_schema(request=RoleLevelsChangeSerializer, responses=RoleLevelsSerializer)
    def patch(self, request: Request) -> Response:
        data = RoleLevelsChangeSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        role = data.validated_data["role"]
        levels = role_levels.change_levels(request.user, role, data.validated_data["levels"])  # type: ignore[arg-type]
        return Response({"role": role.key, "levels": levels})
