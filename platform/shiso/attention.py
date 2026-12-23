"""One attention computation for the overview and scoped client counts. What needs attention comes
from the modules: each lists its sources and their kinds as `ATTENTION` in its `shell.py`."""

import logging
from typing import Any, cast

from drf_spectacular.utils import OpenApiParameter, extend_schema, inline_serializer
from rest_framework import serializers
from rest_framework.exceptions import ValidationError
from rest_framework.pagination import Cursor
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from base import shell_parts
from base.accounts.list_permissions import list_view
from base.accounts.lists import ListPagination
from base.accounts.scoping import authority_of
from base.view_engine.access import who_passes

logger = logging.getLogger(__name__)

SOURCES = shell_parts.load().attention
KIND = {kind.key: kind for source in SOURCES for kind in source.kinds}
KINDS = tuple(KIND)


def _priority(row: dict[str, Any]) -> int:
    """Incidents and failures first, then what can wait; production first within each."""
    return KIND[row["kind"]].urgency * 2 + (not row["production"])


def _rows(request: Request, source: shell_parts.AttentionSource) -> list[dict[str, Any]]:
    """The rows of one source, or none when the caller may not see it; then it is not asked."""
    view = None
    if source.viewset is not None:
        view = list_view(request, source.viewset)
        if not view:
            return []
    elif not who_passes(source.permission, "all", authority_of(request)):
        return []
    declared = {kind.key for kind in source.kinds}
    rows = []
    for row in source.items(request, view):
        if row["kind"] in declared:
            rows.append(row)
        else:
            logger.error("Attention: a row of the kind %r, which its source lacks", row["kind"])
    return rows


def attention_items(request: Request) -> list[dict[str, Any]]:
    # shortcut: materialise the visible collection; use a projection if measured poll cost grows.
    cached: list[dict[str, Any]] | None = getattr(request, "attention_items", None)
    if cached is not None:
        return cached
    items = [
        {**row, "priority": _priority(row)} for source in SOURCES for row in _rows(request, source)
    ]
    request.attention_items = items  # type: ignore[attr-defined]
    return items


def _shown(row: dict[str, Any], what: str) -> str:
    """The row's own `status`, `tone` or `icon`, else that of its kind."""
    return str(row.get(what, getattr(KIND[row["kind"]], what)))


class AttentionSerializer(serializers.Serializer[Any]):
    kind = serializers.ChoiceField(choices=KINDS)
    id = serializers.CharField()
    label = serializers.CharField()  # type: ignore[assignment]
    status = serializers.SerializerMethodField()
    tone = serializers.SerializerMethodField()
    icon = serializers.SerializerMethodField()
    raised_at = serializers.DateTimeField()
    route = serializers.CharField()

    def get_status(self, row: dict[str, Any]) -> str:
        return _shown(row, "status")

    def get_tone(self, row: dict[str, Any]) -> str:
        return _shown(row, "tone")

    def get_icon(self, row: dict[str, Any]) -> str:
        return _shown(row, "icon")


class AttentionPagination(ListPagination):
    """The same envelope/cursor validation, over the heterogeneous computed collection."""

    def paginate_queryset(self, queryset: Any, request: Request, view: Any = None) -> list[Any]:
        self.urgent = request.query_params.get("ordering") == "urgency"
        size = self.get_page_size(request)
        self.base_url = request.build_absolute_uri()
        self.cursor = self.decode_cursor(request)
        self.count = len(queryset)
        self.rows = sorted(queryset, key=self.position)
        self.page = self.rows
        if self.cursor:
            position = str(self.cursor.position or "")
            if position and (
                position.count("|") != (3 if self.urgent else 2) or not position[:4].isdigit()
            ):
                raise ValidationError({"cursor": "Invalid position."})
            reverse = self.cursor.reverse
            self.page = [
                row
                for row in self.rows
                if not position
                or (self.position(row) < position if reverse else self.position(row) > position)
            ]
            if self.cursor.offset:
                raise ValidationError({"cursor": "Invalid offset."})
            self.page = self.page[-size:] if reverse else self.page[:size]
        else:
            self.page = self.page[:size]
        return self.page

    def position(self, row: dict[str, Any]) -> str:
        return f"{row['priority']:04d}|{row['key']}" if self.urgent else str(row["key"])

    def _page_link(self, reverse: bool) -> str | None:
        if not self.page:
            return None
        boundary = self.position(self.page[0 if reverse else -1])
        if not any(
            self.position(row) < boundary if reverse else self.position(row) > boundary
            for row in self.rows
        ):
            return None
        return self.encode_cursor(Cursor(0, reverse, cast(Any, boundary)))


class AttentionView(APIView):
    @extend_schema(
        parameters=[
            OpenApiParameter("cursor", str),
            OpenApiParameter("page_size", {"type": "integer", "minimum": 1, "maximum": 100}),
            OpenApiParameter("client", int),
            OpenApiParameter("search", str),
            OpenApiParameter("ordering", str, enum=["urgency"]),
        ],
        responses=inline_serializer(
            "AttentionPage",
            fields={
                "count": serializers.IntegerField(min_value=0),
                "next": serializers.URLField(allow_null=True),
                "previous": serializers.URLField(allow_null=True),
                "results": AttentionSerializer(many=True),
            },
        ),
    )
    def get(self, request: Request) -> Response:
        if request.query_params.get("ordering", "urgency") != "urgency":
            raise ValidationError({"ordering": "Choose urgency ordering."})
        rows = attention_items(request)
        if "client" in request.query_params:
            try:
                client = int(request.query_params["client"])
            except ValueError:
                raise ValidationError({"client": "Must be an integer."}) from None
            rows = [row for row in rows if client in row["clients"]]
        if needle := request.query_params.get("search", "").strip().lower():
            rows = [
                row
                for row in rows
                if needle in row["label"].lower() or needle in _shown(row, "status").lower()
            ]
        paginator = AttentionPagination()
        page = paginator.paginate_queryset(rows, request, self)
        return paginator.get_paginated_response(AttentionSerializer(page, many=True).data)
