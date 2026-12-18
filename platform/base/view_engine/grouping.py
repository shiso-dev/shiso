"""Grouping uses the ordinary scoped, filtered list; it never serializes record internals."""

from typing import Any, cast

from django.db.models import Count, F, Func, IntegerField, QuerySet, Window
from django.db.models.functions import Trunc
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.exceptions import ValidationError
from rest_framework.request import Request
from rest_framework.response import Response

from base.accounts.lists import ListPagination
from base.view_engine.date_groups import date_group, group_timezone
from base.view_engine.group_keys import resolve_group
from base.view_engine.registry import declarations
from base.view_engine.trimming import trimmed

GROUP_LIMIT = 100


class GroupTotal(Func):
    """SUM(COUNT(DISTINCT pk)) OVER () counts even the groups beyond the limit."""

    function = "SUM"
    window_compatible = True
    output_field = IntegerField()


class GroupedListMixin:
    def grouping_queryset(self, queryset: QuerySet[Any]) -> QuerySet[Any]:
        return cast(
            "QuerySet[Any]", queryset.model._default_manager.filter(pk__in=queryset.values("pk"))
        )

    @extend_schema(
        parameters=[
            OpenApiParameter(
                "group_by",
                str,
                description="Group key; dates accept :day, :week, :month (default), :year.",
            ),
            OpenApiParameter(
                "timezone",
                str,
                description="IANA zone for date groups; defaults to the server time zone.",
            ),
        ]
    )
    def list(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        if "group_by" not in request.query_params:
            return super().list(request, *args, **kwargs)  # type: ignore[misc,no-any-return]
        ListPagination().get_page_size(request)
        if "cursor" in request.query_params:
            raise ValidationError({"cursor": "Expand a group to page its rows."})
        declaration = declarations()[self.ui_model]  # type: ignore[attr-defined]
        key, period = resolve_group(
            trimmed(declaration, request)["list"]["group_by"], request.query_params["group_by"]
        )
        group = next(item for item in declaration.list.group_by if item.key == key)
        labels = group.labels
        view = declaration.view()
        lookup = {**view.filter_params, **getattr(view, "filter_text", {})}[key]
        queryset = self.filter_queryset(self.get_queryset())  # type: ignore[attr-defined]
        # Existing per-record aggregates must not turn one group into a row per record.
        queryset = self.grouping_queryset(queryset)
        # Labels may use only a serializer source already trimmed for this person.
        label_source = (
            declaration.list_serializer().fields[group.label_field].source.replace(".", "__")
            if group.label_field
            else lookup
        )
        value_expression = (
            Trunc(lookup, period, tzinfo=group_timezone(request.query_params.get("timezone", "")))
            if period
            else F(lookup)
        )
        rows = list(
            queryset.order_by()
            .values(
                group_value=value_expression,
                group_label=value_expression if period else F(label_source),
            )
            .annotate(count=Count("pk", distinct=True))
            .annotate(total=Window(GroupTotal(F("count"))))
            .order_by("group_label", "group_value")[: GROUP_LIMIT + 1]
        )
        return Response(
            {
                "groups": [
                    {
                        **(
                            date_group(row["group_value"], period, key)
                            if period
                            else {
                                "value": row["group_value"],
                                "label": labels.get(
                                    str(row["group_value"]),
                                    (
                                        row["group_label"].isoformat()
                                        if hasattr(row["group_label"], "isoformat")
                                        else str(row["group_label"])
                                    ),
                                ),
                            }
                        ),
                        "count": row["count"],
                    }
                    for row in rows[:GROUP_LIMIT]
                ],
                "count": rows[0]["total"] if rows else 0,
                "has_more": len(rows) > GROUP_LIMIT,
            }
        )
