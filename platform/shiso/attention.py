"""One attention computation for the overview and scoped client counts. What needs attention comes
from the modules: each lists its sources and their kinds as `ATTENTION` in its `shell.py`."""

from collections import Counter
from typing import Any, cast

from drf_spectacular.utils import OpenApiParameter, extend_schema, inline_serializer
from rest_framework import serializers
from rest_framework.exceptions import ValidationError
from rest_framework.pagination import Cursor
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from base import shell_parts
from base.accounts.authority import visible_clients
from base.accounts.list_permissions import list_view
from base.accounts.lists import ListPagination
from base.accounts.scoping import authority_of
from base.tenancy.api import ClientViewSet
from base.view_engine.filters import by_field, search_terms

SOURCES = shell_parts.load().attention
KIND = {kind.key: kind for source in SOURCES for kind in source.kinds}
KINDS = tuple(KIND)


SEARCH_FIELDS = ("client", "label")
LAST = 9999  # four digits, as in `AttentionPagination`


def _severity(tone: str) -> int:
    return {"danger": 0, "warning": 1}.get(tone, 2)


def _priority(row: dict[str, Any]) -> int:
    """Incidents and failures first, then what can wait; within each, production first, then by
    tone: critical ("danger"), warning, the rest."""
    urgency = KIND[row["kind"]].urgency
    return urgency * 6 + (not row["production"]) * 3 + _severity(_shown(row, "tone"))


def _client_names(request: Request) -> dict[int, str]:
    """The clients the caller may see. No other is named, counted or searched."""
    if list_view(request, ClientViewSet) is None:
        return {}
    # not the list's own rows: those join projects and environments for its counts
    return dict(visible_clients(authority_of(request)).values_list("pk", "name"))


def _with_clients(row: dict[str, Any], names: dict[int, str]) -> dict[str, Any]:
    seen = sorted(row["clients"] & names.keys(), key=lambda pk: (names[pk], pk))
    more = f" and {len(seen) - 1} more" if len(seen) > 1 else ""
    return {
        **row,
        "clients": set(seen),
        "client": seen[0] if seen else None,
        "client_name": f"{names[seen[0]]}{more}" if seen else "",
        "client_names": [names[pk] for pk in seen],
        "priority": _priority(row),
    }


def attention_items(request: Request) -> list[dict[str, Any]]:
    # shortcut: materialise the visible collection; use a projection if measured poll cost grows.
    cached: list[dict[str, Any]] | None = getattr(request, "attention_items", None)
    if cached is not None:
        return cached
    names = _client_names(request)
    items = [
        _with_clients(row, names)
        for source in SOURCES
        for row in shell_parts.attention_rows(request, source)
    ]
    request.attention_items = items  # type: ignore[attr-defined]
    return items


def _shown(row: dict[str, Any], what: str) -> str:
    """The row's own `status`, `tone` or `icon`, else that of its kind."""
    return str(row.get(what, getattr(KIND[row["kind"]], what)))


def _one_line(rows: list[dict[str, Any]], client: int | None) -> dict[str, Any]:
    """The rows of a kind with a `list_route`, as the line that opens them. It stands below every
    row, so that the position of a record in the list is the number the pager counts."""
    kind = KIND[rows[0]["kind"]]
    raised = min(row["raised_at"] for row in rows)
    line = {
        "kind": kind.key,
        "id": "all",
        "label": f"{len(rows)} {kind.list_items}",
        "detail": kind.list_detail,
        "count": len(rows),
        "raised_at": raised,
        "route": kind.list_route + (f"&client={client}" if client is not None else ""),
        "list_label": kind.list_items.capitalize(),
        "clients": set(),
        "production": any(row["production"] for row in rows),
        "key": f"{raised.isoformat()}|{kind.key}|all",
    }
    return {**_with_clients(line, {}), "priority": LAST}


def _folded(rows: list[dict[str, Any]], client: int | None) -> list[dict[str, Any]]:
    many = Counter(row["kind"] for row in rows if KIND[row["kind"]].list_route)
    folded = [kind for kind, number in many.items() if number > 1]
    return [row for row in rows if row["kind"] not in folded] + [
        _one_line([row for row in rows if row["kind"] == kind], client) for kind in folded
    ]


def _chosen_kinds(request: Request) -> set[str]:
    if "filter" not in request.query_params:
        return set()
    chosen = set(request.query_params["filter"].split(","))
    if chosen - KIND.keys():
        raise ValidationError({"filter": "Contains an unsupported filter."})
    return chosen


def _client(request: Request) -> int | None:
    if "client" not in request.query_params:
        return None
    try:
        return int(request.query_params["client"])
    except ValueError:
        raise ValidationError({"client": "Must be an integer."}) from None


def _mine(request: Request) -> bool:
    value = request.query_params.get("mine", "false")
    if value not in ("true", "false"):
        raise ValidationError({"mine": "Must be true or false."})
    return value == "true"


def _found(row: dict[str, Any], needle: str, field: str) -> bool:
    texts = {"label": [row["label"]], "client": row["client_names"]}
    everything = [row["label"], row.get("detail", ""), _shown(row, "status"), *row["client_names"]]
    return any(needle in text.lower() for text in texts.get(field, everything))


def _narrowed(request: Request, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """By kind (any of them), client and search, then the folding: a searched page shows each row,
    for the list that a folded line opens could not show the same."""
    chosen, client = _chosen_kinds(request), _client(request)
    fields = request.query_params.get("search_field", "").split(",")
    if set(fields) - {"", *SEARCH_FIELDS}:
        raise ValidationError({"search_field": "Contains an unsupported search field."})
    if chosen:
        rows = [row for row in rows if row["kind"] in chosen]
    if client is not None:
        rows = [row for row in rows if client in row["clients"]]
    if _mine(request):  # the number in the header: what is urgent, and what this person decides
        urgent = shell_parts.URGENT
        rows = [row for row in rows if KIND[row["kind"]].urgency == urgent or row.get("mine")]
    searched = search_terms(request.query_params)
    if terms := [(field, text.strip().lower()) for field, text in searched if text.strip()]:
        for field, texts in by_field(terms).items():
            rows = [row for row in rows if any(_found(row, text, field) for text in texts)]
        return rows
    return _folded(rows, client)


class AttentionSerializer(serializers.Serializer[Any]):
    kind = serializers.ChoiceField(choices=KINDS)
    id = serializers.CharField()
    label = serializers.CharField()  # type: ignore[assignment]
    detail = serializers.CharField(default="", help_text="What is wrong, or empty.")
    requested_by = serializers.CharField(default="", help_text="Of a failed or waiting operation.")
    requested_at = serializers.DateTimeField(allow_null=True, default=None)
    status = serializers.SerializerMethodField()
    tone = serializers.SerializerMethodField()
    icon = serializers.SerializerMethodField()
    raised_at = serializers.DateTimeField()
    route = serializers.CharField()
    client = serializers.IntegerField(
        allow_null=True, default=None, help_text="The first of the row's clients."
    )
    client_name = serializers.CharField(default="", help_text="The clients the caller sees.")
    count = serializers.IntegerField(default=1, help_text="What the row stands for.")
    list_label = serializers.CharField(default="", help_text="The list a folded row opens.")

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
            OpenApiParameter(
                "search_field",
                str,
                description=f"Of {', '.join(SEARCH_FIELDS)}; several split by commas, "
                "one per line of `search`.",
            ),
            OpenApiParameter("filter", str, description="Kinds, comma-separated (any of them)."),
            OpenApiParameter("ordering", str, enum=["urgency"]),
            OpenApiParameter(
                "mine", bool, description="Only what is urgent and the approvals you may decide."
            ),
        ],
        responses=inline_serializer(
            "AttentionPage",
            fields={
                "count": serializers.IntegerField(min_value=0),
                "next": serializers.URLField(allow_null=True),
                "previous": serializers.URLField(allow_null=True),
                "results": AttentionSerializer(many=True),
                "folded": serializers.IntegerField(
                    min_value=0, help_text="The lines of `count` that each open a list."
                ),
                "filters": inline_serializer(
                    "AttentionFilter",
                    fields={"key": serializers.CharField(), "label": serializers.CharField()},
                    many=True,
                ),
            },
        ),
    )
    def get(self, request: Request) -> Response:
        if request.query_params.get("ordering", "urgency") != "urgency":
            raise ValidationError({"ordering": "Choose urgency ordering."})
        rows = attention_items(request)
        # the kinds to offer: the person's, and any already chosen so that its chip keeps a name
        kinds = {row["kind"] for row in rows} | _chosen_kinds(request)
        paginator = AttentionPagination()
        shown = _narrowed(request, rows)
        page = paginator.paginate_queryset(shown, request, self)
        response = paginator.get_paginated_response(AttentionSerializer(page, many=True).data)
        response.data["folded"] = sum(1 for row in shown if row.get("list_label"))
        response.data["filters"] = [
            {"key": key, "label": kind.status}
            for key, kind in sorted(
                KIND.items(),
                key=lambda item: (item[1].urgency, not item[1].first, _severity(item[1].tone)),
            )
            if key in kinds
        ]
        return response
