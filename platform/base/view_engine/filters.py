"""Declared presets and strictly validated typed browser conditions only narrow scoped lists."""

from functools import partial
from typing import Any, cast

from django.db.models import QuerySet
from rest_framework.exceptions import ValidationError
from rest_framework.filters import BaseFilterBackend
from rest_framework.request import Request
from rest_framework.settings import api_settings

from base.accounts.lists import ListSearchFilter
from base.inheritance import searchable
from base.view_engine.conditions import condition_query, filter_options, read_conditions, shown_as
from base.view_engine.domains import to_q
from base.view_engine.registry import declarations
from base.view_engine.trimming import trimmed


class FieldSearchFilter(ListSearchFilter):
    def get_search_fields(self, view: Any, request: Request) -> list[str]:
        declaration = declarations()[view.ui_model]
        visible = declaration.list_serializer(context={"request": request}).visible_fields()
        fields = [
            field
            for field in (super().get_search_fields(view, request) or [])
            if shown_as(field) in visible and field in declaration.list.search
        ]
        if "search_field" in request.query_params:
            key = request.query_params["search_field"]
            if key not in fields:
                raise ValidationError({"search_field": "Contains an unsupported search field."})
            return [key]
        return fields

    def get_schema_operation_parameters(self, view: Any) -> list[dict[str, Any]]:
        return [
            *super().get_schema_operation_parameters(view),
            {
                "name": "search_field",
                "in": "query",
                "required": False,
                "schema": {"type": "string"},
                "description": "Restrict search to one declared search field.",
            },
        ]


class DeclaredFilterBackend(BaseFilterBackend):
    def filter_queryset(
        self, request: Request, queryset: QuerySet[Any], view: Any
    ) -> QuerySet[Any]:
        if "filter" not in request.query_params:
            return queryset
        declaration = declarations()[view.ui_model]
        allowed = {node["key"] for node in trimmed(declaration, request)["filters"]["children"]}
        presets = {node.key: node for node in declaration.filters.children}
        mapping: dict[str, Any] = {**view.filter_params, **getattr(view, "filter_text", {})}
        for name, method in searchable(queryset.model).items():
            mapping[name] = partial(getattr(queryset.model, method), request)
        for key in dict.fromkeys(request.query_params["filter"].split(",")):  # each once
            if key not in allowed:
                raise ValidationError({"filter": "Contains an unsupported filter."})
            queryset = queryset.filter(to_q(presets[key].domain, mapping, queryset.model))
        return queryset

    def get_schema_operation_parameters(self, view: Any) -> list[dict[str, Any]]:
        return [
            {
                "name": "filter",
                "in": "query",
                "required": False,
                "schema": {"type": "string"},
                "description": "Comma-separated server-declared filter keys (AND).",
            }
        ]


class CustomConditionBackend(BaseFilterBackend):
    def filter_queryset(
        self, request: Request, queryset: QuerySet[Any], view: Any
    ) -> QuerySet[Any]:
        if "domain" not in request.query_params:
            return queryset
        declaration = declarations()[view.ui_model]
        domain = read_conditions(
            request.query_params["domain"], filter_options(declaration, request)
        )
        mapping = {**view.filter_params, **getattr(view, "filter_text", {})}
        return queryset.filter(condition_query(domain, queryset, mapping))

    def get_schema_operation_parameters(self, view: Any) -> list[dict[str, Any]]:
        return [
            {
                "name": "domain",
                "in": "query",
                "required": False,
                "schema": {"type": "string"},
                "description": "Bounded JSON conditions over caller-readable, typed filter fields.",
            }
        ]


DECLARED_FILTER_BACKENDS = [
    *(
        FieldSearchFilter if backend is ListSearchFilter else backend
        for backend in cast(list[type[BaseFilterBackend]], api_settings.DEFAULT_FILTER_BACKENDS)
    ),
    DeclaredFilterBackend,
    CustomConditionBackend,
]
