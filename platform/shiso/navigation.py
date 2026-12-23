"""Per-app menu declarations, filtered by the corresponding list endpoint's permissions."""

import logging
from typing import Any

from drf_spectacular.utils import PolymorphicProxySerializer, extend_schema
from rest_framework import serializers
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from base.accounts.permissions import IsAuthenticated
from base.view_engine.menu import navigation_for
from shiso.client_actions import ActionSerializer


class MenuSectionSerializer(serializers.Serializer[Any]):
    key = serializers.CharField()
    label = serializers.CharField()  # type: ignore[assignment]


class MenuItemSerializer(serializers.Serializer[Any]):
    key = serializers.CharField()
    label = serializers.CharField()  # type: ignore[assignment]
    route = serializers.CharField()
    action = ActionSerializer()
    icon = serializers.CharField(required=False)  # a Lucide icon name, when the menu has one
    section = MenuSectionSerializer(required=False)  # the heading it sits under


class MenuAppSerializer(serializers.Serializer[Any]):
    key = serializers.CharField()
    label = serializers.CharField()  # type: ignore[assignment]
    items = MenuItemSerializer(many=True)
    icon = serializers.CharField(required=False)


class NavigationSerializer(serializers.Serializer[Any]):
    hash = serializers.CharField()
    version = serializers.IntegerField()
    apps = MenuAppSerializer(many=True)


class LegacyMenuItemSerializer(serializers.Serializer[Any]):
    key = serializers.CharField()
    label = serializers.CharField()  # type: ignore[assignment]
    route = serializers.CharField()


class LegacyMenuAppSerializer(serializers.Serializer[Any]):
    key = serializers.CharField()
    label = serializers.CharField()  # type: ignore[assignment]
    items = LegacyMenuItemSerializer(many=True)


class LegacyNavigationSerializer(serializers.Serializer[Any]):
    hash = serializers.CharField()
    apps = LegacyMenuAppSerializer(many=True)


class NavigationQuerySerializer(serializers.Serializer[Any]):
    version = serializers.ChoiceField(choices=[1, 2], default=1)


class NavigationView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        parameters=[NavigationQuerySerializer],
        responses=PolymorphicProxySerializer(
            component_name="NavigationResponse",
            serializers=[NavigationSerializer, LegacyNavigationSerializer],
            resource_type_field_name=None,
        ),
    )
    def get(self, request: Request) -> Response:
        query = NavigationQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        version = query.validated_data["version"]
        headers = {"Cache-Control": "no-cache"}
        if version == 1:
            logging.getLogger(__name__).warning("Navigation v1 is deprecated; request version=2.")
            headers["Deprecation"] = "true"
        return Response(navigation_for(request, version), headers=headers)
