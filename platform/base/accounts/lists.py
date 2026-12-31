"""Shared list contract. Callers must supply an already scoped queryset and safe allowlists."""

from base64 import b64decode
from typing import Any
from urllib.parse import parse_qs

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import BooleanField, Q, QuerySet
from rest_framework.exceptions import ValidationError
from rest_framework.filters import OrderingFilter, SearchFilter
from rest_framework.pagination import Cursor, CursorPagination
from rest_framework.request import Request
from rest_framework.response import Response

from base.configuration.values import settings_value


class ListOrderingFilter(OrderingFilter):
    """Require an explicit allowlist; never silently discard an invalid requested field."""

    def get_ordering(self, request: Request, queryset: QuerySet[Any], view: Any) -> tuple[str, ...]:
        default = getattr(view, "ordering", ("pk",))
        if isinstance(default, str):
            default = (default,)
        ordering = tuple(default)
        if "ordering" in request.query_params:
            ordering = tuple(part.strip() for part in request.query_params["ordering"].split(","))
            allowed = getattr(view, "ordering_fields", ("pk",))
            if any(not field or field.removeprefix("-") not in allowed for field in ordering):
                raise ValidationError({"ordering": "Contains an unsupported field."})
        # A primary key already earlier in the ordering makes later terms redundant.
        key = queryset.model._meta.pk.name
        for index, field in enumerate(ordering):
            if field.removeprefix("-") in {"pk", key}:
                return ordering[: index + 1]
        return (*ordering, "pk")


def _is_boolean(queryset: QuerySet[Any], lookup: str) -> bool:
    """Only a boolean field (or annotation) reads true and false as 1 and 0."""
    if lookup in queryset.query.annotations:
        return isinstance(queryset.query.annotations[lookup].output_field, BooleanField)
    meta = queryset.model._meta
    *path, last = lookup.split("__")
    if path and path[0] in queryset.query._filtered_relations:  # type: ignore[attr-defined]
        path[0] = queryset.query._filtered_relations[path[0]].relation_name  # type: ignore[attr-defined]
    for name in path:
        meta = meta.get_field(name).related_model._meta
    return isinstance(meta.get_field(last), BooleanField)


def _integer(request: Request, parameter: str, *, boolean: bool = False) -> int:
    raw = request.query_params[parameter]
    if boolean:
        raw = {"true": "1", "false": "0"}.get(raw.lower(), raw)
    try:
        return int(raw)
    except ValueError:
        raise ValidationError({parameter: "Must be an integer."}) from None


class ListSearchFilter(SearchFilter):
    """Integer equality filters, those by another record and DRF search, always narrowing the
    supplied queryset."""

    def filter_queryset(
        self, request: Request, queryset: QuerySet[Any], view: Any
    ) -> QuerySet[Any]:
        records = getattr(view, "filter_records", {})  # a name in both is matched by this one
        for parameter, lookup in getattr(view, "filter_params", {}).items():
            if parameter in request.query_params and parameter not in records:
                value = _integer(request, parameter, boolean=_is_boolean(queryset, lookup))
                queryset = queryset.filter(**{lookup: value})
        for parameter, belongs in records.items():
            if parameter in request.query_params:
                queryset = queryset.filter(belongs(request.user, _integer(request, parameter)))
        for parameter, lookup in getattr(view, "filter_text", {}).items():
            if parameter in request.query_params:
                text_value = request.query_params[parameter]
                field = queryset.model._meta.get_field(lookup)
                if field.choices and text_value not in dict(field.flatchoices):
                    raise ValidationError({parameter: "Unsupported value."})
                queryset = queryset.filter(**{lookup: text_value})
        return super().filter_queryset(request, queryset, view)

    def get_schema_operation_parameters(self, view: Any) -> list[dict[str, Any]]:
        parameters = super().get_schema_operation_parameters(view)
        kinds = {"filter_params": "integer", "filter_records": "integer", "filter_text": "string"}
        names = {
            name: kind for attribute, kind in kinds.items() for name in getattr(view, attribute, {})
        }
        parameters.extend(
            {"name": name, "in": "query", "required": False, "schema": {"type": kind}}
            for name, kind in names.items()
        )
        return parameters


class ListPagination(CursorPagination):
    page_size_query_param = "page_size"
    max_page_size = 100
    ordering: tuple[str, ...] = ("pk",)

    def get_page_size(self, request: Request) -> int:
        try:
            size = int(request.query_params.get("page_size", settings_value("base.list_page_size")))
        except ValueError:
            raise ValidationError({"page_size": "Must be an integer from 1 to 100."}) from None
        if not 1 <= size <= self.max_page_size:
            raise ValidationError({"page_size": "Must be an integer from 1 to 100."})
        return size

    def get_ordering(self, request: Request, queryset: QuerySet[Any], view: Any) -> tuple[str, ...]:
        return ListOrderingFilter().get_ordering(request, queryset, view)

    def decode_cursor(self, request: Request) -> Cursor | None:
        encoded = request.query_params.get(self.cursor_query_param)
        if encoded is None:
            return None
        try:
            decoded = b64decode(encoded.encode("ascii"), validate=True).decode("ascii")
            tokens = parse_qs(decoded, keep_blank_values=True, strict_parsing=True)
            if not tokens or set(tokens) - {"o", "r", "p"}:
                raise ValueError
            if any(len(values) != 1 for values in tokens.values()):
                raise ValueError
            if not 0 <= int(tokens.get("o", ["0"])[0]) <= self.offset_cutoff:
                raise ValueError
            if tokens.get("r", ["0"])[0] not in {"0", "1"}:
                raise ValueError
        except (ValueError, UnicodeError):
            raise ValidationError({"cursor": "Invalid cursor."}) from None
        return super().decode_cursor(request)

    def paginate_queryset(
        self, queryset: Any, request: Request, view: Any = None
    ) -> list[Any] | None:
        self.get_page_size(request)
        # Validate the position using the first ordering field before DRF builds its lookup.
        self.ordering = self.get_ordering(request, queryset, view)
        cursor = self.decode_cursor(request)
        if cursor is not None and cursor.position is not None:
            name = self.ordering[0].removeprefix("-")
            if name in queryset.query.annotations:
                field = queryset.query.annotations[name].output_field
            elif name == "pk":
                field = queryset.model._meta.pk
            else:
                field = queryset.model._meta.get_field(name)
            # a generated column reads a value as the type it is generated as
            field = getattr(field, "output_field", field)
            try:
                field.to_python(cursor.position)
            except (DjangoValidationError, ValueError, OverflowError):
                raise ValidationError({"cursor": "Invalid position."}) from None
        self.count = queryset.count()
        self.queryset = queryset
        return super().paginate_queryset(queryset, request, view)

    def _page_link(self, reverse: bool) -> str | None:
        if not (self.has_previous if reverse else self.has_next):
            return None
        if not self.page:
            return super().get_previous_link() if reverse else super().get_next_link()
        boundary = self.page[0] if reverse else self.page[-1]
        first, *rest = self.ordering
        name = first.removeprefix("-")
        position: Any = str(getattr(boundary, name))  # DRF positions are strings; stubs say int.
        if name in {"pk", self.queryset.model._meta.pk.name}:
            return self.encode_cursor(Cursor(0, reverse, position))
        # Anchor outside the tie group, then skip its already-seen rows. DRF's default
        # direction switch can skip a whole tie group or repeat part of the prior page.
        lookup = "gt" if first.startswith("-") != reverse else "lt"
        adjacent = self.queryset.filter(**{f"{name}__{lookup}": position})
        adjacent_order = first if reverse else (name if first.startswith("-") else f"-{name}")
        anchor = adjacent.order_by(adjacent_order).values_list(name, flat=True).first()
        equal: dict[str, Any] = {}
        seen = Q(pk__in=[])
        for field in rest:
            key = field.removeprefix("-")
            value = getattr(boundary, key)
            comparison = "gt" if field.startswith("-") != reverse else "lt"
            seen |= Q(**equal, **{f"{key}__{comparison}": value})
            equal[key] = value
        seen |= Q(**equal)
        offset = self.queryset.filter(**{name: position}).filter(seen).count()
        anchor_position: Any = None if anchor is None else str(anchor)
        return self.encode_cursor(Cursor(offset, reverse, anchor_position))

    def get_next_link(self) -> str | None:
        return self._page_link(False)

    def get_previous_link(self) -> str | None:
        return self._page_link(True)

    def get_paginated_response(self, data: Any) -> Response:
        response = super().get_paginated_response(data)
        response.data = {"count": self.count, **response.data}
        return response

    def get_paginated_response_schema(self, schema: dict[str, Any]) -> dict[str, Any]:
        result = super().get_paginated_response_schema(schema)
        result["required"] = ["count", "next", "previous", "results"]
        result["properties"] = {"count": {"type": "integer", "minimum": 0}, **result["properties"]}
        return result

    def get_schema_operation_parameters(self, view: Any) -> list[dict[str, Any]]:
        parameters = super().get_schema_operation_parameters(view)
        parameters[1]["schema"].update(minimum=1, maximum=100, default=25)  # the shipped default
        return parameters
