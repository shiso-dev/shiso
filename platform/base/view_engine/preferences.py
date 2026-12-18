"""Visible columns belong to one person; their order follows the declaration."""

from typing import Any, cast

from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from base.accounts.models import ColumnPreference, User
from base.view_engine.declarations import ModelViews
from base.view_engine.saved_filters import model_for
from base.view_engine.trimming import trimmed


class ColumnsSerializer(serializers.Serializer[Any]):
    columns = serializers.ListField(child=serializers.CharField(max_length=150), max_length=100)


def visible_columns(declaration: ModelViews, request: Request) -> list[dict[str, Any]]:
    columns = trimmed(declaration, request)["list"]["children"]
    saved = ColumnPreference.objects.filter(
        user=cast(User, request.user), view_key=declaration.list.key
    ).first()
    if saved is None:
        return [node for node in columns if not node.get("optional")] or list(columns)
    chosen = [node for node in columns if node["key"] in saved.columns]
    return chosen or list(columns)


class ColumnPreferencesView(APIView):
    @extend_schema(responses=ColumnsSerializer)
    def get(self, request: Request, model: str) -> Response:
        declaration = model_for(request, model)
        return Response(
            {"columns": [node["key"] for node in visible_columns(declaration, request)]}
        )

    @extend_schema(request=ColumnsSerializer, responses=ColumnsSerializer)
    def patch(self, request: Request, model: str) -> Response:
        declaration = model_for(request, model)
        serializer = ColumnsSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        allowed = [node["key"] for node in trimmed(declaration, request)["list"]["children"]]
        ColumnPreference.objects.update_or_create(
            user=cast(User, request.user),
            view_key=declaration.list.key,
            defaults={
                "columns": [key for key in allowed if key in serializer.validated_data["columns"]]
            },
        )
        return self.get(request, model)

    @extend_schema(responses={200: ColumnsSerializer})
    def delete(self, request: Request, model: str) -> Response:
        declaration = model_for(request, model)
        ColumnPreference.objects.filter(
            user=cast(User, request.user), view_key=declaration.list.key
        ).delete()
        return self.get(request, model)
