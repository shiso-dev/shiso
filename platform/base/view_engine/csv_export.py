"""Visible columns only, 250-row batches, capped at 10,000 data rows per export."""

import csv
import json
from collections.abc import Iterator
from itertools import islice
from typing import Any, cast

from django.http import StreamingHttpResponse
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.request import Request
from rest_framework.views import APIView

from base.accounts.models import User
from base.audit import services as audit
from base.configuration.values import settings_value
from base.view_engine.group_keys import resolve_group
from base.view_engine.preferences import visible_columns
from base.view_engine.saved_filters import model_for
from base.view_engine.trimming import trimmed

BATCH_SIZE = 250


class Echo:
    def write(self, value: str) -> str:
        return value


def safe_cell(value: str) -> str:
    return "'" + value if value.startswith(("=", "+", "-", "@", "\t", "\r")) else value


def cell(node: dict[str, Any], record: dict[str, Any]) -> str:
    value = record.get(node.get("display_field") or node["field"])
    widget = node.get("widget", "text")
    if widget == "environment_type" and isinstance(value, str):
        return value.capitalize()
    if widget == "person" and isinstance(value, dict):
        return str(value.get("display_name", ""))
    if widget == "reference" and isinstance(value, list):
        # The serializer's name rule has already withheld names the caller cannot open.
        return ", ".join(str(item.get("name", item.get("type", ""))) for item in value)
    if widget == "observed" and isinstance(value, dict):
        freshness = str(value.get("freshness", ""))
        word = str(node.get("looks", {}).get(freshness, {}).get("label", "Not checked yet"))
        return word + (f" · {value['observed_at']}" if value.get("observed_at") else "")
    # Time values are already ISO 8601 from the serializer. Never dump objects as JSON.
    return str(value) if isinstance(value, (str, int, float, bool)) else ""


class CsvExportView(APIView):
    @extend_schema(
        parameters=[
            OpenApiParameter(name, str)
            for name in ("filter", "search", "search_field", "domain", "ordering", "group_by")
        ],
        responses={(200, "text/csv"): OpenApiTypes.BINARY},
        description=(
            "Export the scoped list with personal visible columns; limited to the setting "
            "Most rows in one export. "
            "Equality filters use the ordinary list parameters."
        ),
    )
    def get(self, request: Request, model: str) -> StreamingHttpResponse:
        declaration = model_for(request, model)
        view = declaration.view(request=request, kwargs={}, action="list", detail=False)
        view.format_kwarg = None  # `get_serializer_context` reads it; some views add authority
        queryset = view.filter_queryset(view.get_queryset())
        if "group_by" in request.query_params:
            key, _ = resolve_group(
                trimmed(declaration, request)["list"]["group_by"], request.query_params["group_by"]
            )
            lookup = {**view.filter_params, **getattr(view, "filter_text", {})}[key]
            queryset = queryset.order_by(lookup, *queryset.query.order_by)
        columns = visible_columns(declaration, request)
        limit = int(settings_value("base.export_row_limit"))
        truncated = queryset.count() > limit
        audit_filter = json.dumps(
            {
                name: request.query_params[name]
                for name in (
                    "filter",
                    "search",
                    "ordering",
                    "group_by",
                    "domain",
                    "search_field",
                    *view.filter_params,
                    *getattr(view, "filter_text", {}),
                    *getattr(view, "filter_records", {}),
                )
                if name in request.query_params
            },
            sort_keys=True,
        )

        def stream() -> Iterator[str]:
            writer = csv.writer(Echo())
            count = 0
            try:
                yield "\ufeff" + writer.writerow([safe_cell(node["label"]) for node in columns])
                rows = iter(queryset[:limit].iterator(chunk_size=BATCH_SIZE))
                while batch := list(islice(rows, BATCH_SIZE)):
                    data = declaration.list_serializer(
                        batch, many=True, context=view.get_serializer_context()
                    ).data
                    for record in data:
                        count += 1
                        yield writer.writerow([safe_cell(cell(node, record)) for node in columns])
                if truncated:
                    yield writer.writerow(
                        [f"Export limited to {limit:,} rows. Narrow the list to export more."]
                    )
            finally:
                audit.record(
                    cast(User, request.user),
                    "list.exported",
                    ("list", model),
                    detail={
                        "model": model,
                        "filters": audit_filter,
                        "row_count": count,
                        "columns": ",".join(node["key"] for node in columns),
                        "truncated": truncated,
                    },
                )

        filename = f"{declaration.route.strip('/')}-{timezone.now():%Y-%m-%d}.csv"
        return StreamingHttpResponse(
            stream(),
            content_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "X-Export-Truncated": str(truncated).lower(),
                "X-Export-Row-Limit": str(limit),
                "Cache-Control": "no-store",
            },
        )
