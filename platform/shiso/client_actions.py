"""Installed applications declare client actions through their navigation items."""

from typing import Any

from django.http import Http404
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView


class ChildListSerializer(serializers.Serializer[Any]):
    route = serializers.CharField()
    label = serializers.CharField()  # type: ignore[assignment]
    creates = serializers.BooleanField()
    create_label = serializers.CharField(allow_blank=True)
    nested = serializers.BooleanField()


class ActionSerializer(serializers.Serializer[Any]):
    type = serializers.ChoiceField(choices=["window", "client"])
    model = serializers.CharField(required=False)
    views = serializers.ListField(child=serializers.CharField(), required=False)
    creates = serializers.BooleanField(required=False)
    create_label = serializers.CharField(required=False)
    tag = serializers.CharField(required=False)
    parameters = serializers.DictField(child=serializers.CharField())
    child_routes = serializers.ListField(child=serializers.CharField(), required=False)
    child_lists = serializers.ListField(child=ChildListSerializer(), required=False)


class ClientActionView(APIView):
    @extend_schema(
        parameters=[OpenApiParameter("route", str)], responses={200: ActionSerializer, 404: None}
    )
    def get(self, request: Request, tag: str) -> Response:
        from base.view_engine.menu import declared_groups

        matches = []
        for group in declared_groups():
            for item in group.items:
                if (
                    item.tag == tag
                    and item.allowed(request)
                    and request.query_params.get("route", item.route) == item.route
                ):
                    matches.append(item)
        if len(matches) == 1:
            return Response(matches[0].action(request), headers={"Cache-Control": "no-store"})
        raise Http404
