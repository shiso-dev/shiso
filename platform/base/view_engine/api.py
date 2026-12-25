"""A metadata endpoint with the same list gate as navigation and search."""

from typing import Any

from django.http import Http404
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from base.accounts.list_permissions import may_read
from base.view_engine.registry import declarations
from base.view_engine.trimming import trimmed


class ViewsSerializer(serializers.Serializer[Any]):
    hash = serializers.CharField()
    list = serializers.JSONField()
    form = serializers.JSONField()
    filters = serializers.JSONField()
    actions = serializers.JSONField()
    resource = serializers.JSONField()
    view_mode = serializers.ListField(child=serializers.CharField())
    card = serializers.JSONField(required=False)
    workspace = serializers.JSONField(required=False)
    workspace_parent = serializers.JSONField(required=False)

    def get_fields(self) -> dict[str, serializers.Field[Any, Any, Any, Any]]:
        fields = super().get_fields()
        # "create" is already a BaseSerializer method, so it cannot be a class attribute.
        fields["create"] = serializers.JSONField()
        return fields


class ViewsView(APIView):
    @extend_schema(
        parameters=[OpenApiParameter("model", str, OpenApiParameter.PATH)],
        responses={200: ViewsSerializer, 404: None},
    )
    def get(self, request: Request, model: str) -> Response:
        models = declarations()
        declaration = models.get(model) or next(
            (
                item
                for item in models.values()
                # a record picker knows only the address of the model's API
                if item.route == f"/{model}" or item.endpoint == f"/api/v1/models/{model}/"
            ),
            None,
        )
        if declaration is None or not may_read(request, declaration.view):
            raise Http404
        return Response(trimmed(declaration, request), headers={"Cache-Control": "no-cache"})
