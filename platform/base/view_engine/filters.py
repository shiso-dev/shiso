"""Declared presets and strictly validated typed browser conditions only narrow scoped lists."""

from collections.abc import Iterable, Mapping
from functools import partial
from itertools import zip_longest
from typing import Any, cast

from django.db.models import Q, QuerySet
from rest_framework.exceptions import ValidationError
from rest_framework.fields import CharField
from rest_framework.filters import BaseFilterBackend, SearchFilter, search_smart_split
from rest_framework.request import Request
from rest_framework.settings import api_settings

from base.accounts.lists import ListSearchFilter
from base.inheritance import searchable
from base.view_engine.conditions import column_of, condition_query, filter_options, read_conditions
from base.view_engine.domains import to_q
from base.view_engine.registry import declarations
from base.view_engine.trimming import trimmed

MAX_SEARCHES = 20


def search_terms(params: Any) -> list[tuple[str, str]]:
    """The searches of an address as (field, text): `search` holds one text per line, and
    `search_field` as many fields, split by commas. An empty field means all fields; a text without
    a field looks in all, a field without a text narrows nothing."""
    # DRF's own check of a search text: several searches never reach the copy in its filter
    check = CharField(trim_whitespace=False, allow_blank=True)
    try:
        texts = check.run_validation(params.get("search", "")).split("\n")
    except ValidationError as error:
        raise ValidationError({"search": error.detail}) from None
    fields = params.get("search_field", "").split(",")
    terms = [(field, text) for field, text in zip_longest(fields, texts, fillvalue="") if text]
    if len(terms) > MAX_SEARCHES:
        raise ValidationError({"search": f"At most {MAX_SEARCHES} searches at once."})
    return terms


def field_of(key: str) -> str:
    """The field a search asks, or the filter a key names. The key may carry a number (`name~1`):
    what was added to a favourite that already holds the field, or a filter of the same group, and
    so must match as well as the favourite's."""
    return key.partition("~")[0]


def by_field(terms: list[tuple[str, str]]) -> dict[str, list[str]]:
    """Two keys must both match; two texts of one key, either."""
    grouped: dict[str, list[str]] = {}
    for field, text in terms:
        grouped.setdefault(field, []).append(text)
    return grouped


def keys_named(word: str, names: Mapping[Any, str]) -> list[Any]:
    """The keys whose word, as a person reads it, holds `word`."""
    return [key for key, name in names.items() if word.casefold() in str(name).casefold()]


class WordSearchFilter(SearchFilter):
    """A column the database does not hold as text is searched by `search_words`:
    `{search field: (request, word) -> Q}`. Every word must be in one of the fields."""

    def filter_queryset(
        self, request: Request, queryset: QuerySet[Any], view: Any
    ) -> QuerySet[Any]:
        fields = list(self.get_search_fields(view, request) or ())
        words = getattr(view, "search_words", {})
        if not set(fields) & set(words):
            return super().filter_queryset(request, queryset, view)
        for term in self.get_search_terms(request):
            either = Q()
            for name in fields:
                if name in words:
                    either |= words[name](request, term)
                else:
                    either |= Q(**{f"{name}__icontains": term})
            queryset = queryset.filter(either)
        return queryset


def sent_fields(view: Any, request: Request, lookups: Iterable[str]) -> list[str]:
    """Of the lookups the list declares for its search, those whose column this person is sent."""
    declaration = declarations()[view.ui_model]
    serializer = declaration.list_serializer(context={"request": request})
    visible, columns = serializer.visible_fields(), serializer.fields
    return [
        field
        for field in lookups
        if field in declaration.list.search and column_of(field, columns, visible)
    ]


class FieldSearchFilter(ListSearchFilter, WordSearchFilter):
    one: tuple[str, str] | None = None  # the search being applied, when there are several

    def filter_queryset(
        self, request: Request, queryset: QuerySet[Any], view: Any
    ) -> QuerySet[Any]:
        terms = search_terms(request.query_params)
        fields = request.query_params.get("search_field", "").split(",")
        if len(terms) < 2 and len(fields) < 2:
            return super().filter_queryset(request, queryset, view)
        self.one = ("", "")  # no search yet: the equality filters only
        queryset = super().filter_queryset(request, queryset, view)
        # every named field, also one that has no text
        if set(map(field_of, fields)) - {"", *self.get_search_fields(view, request)}:
            raise ValidationError({"search_field": "Contains an unsupported search field."})
        base = queryset  # each key's subquery from this, or the query doubles with every key
        for field, texts in by_field(terms).items():
            either = Q()
            for text in texts:
                self.one = (field, text)
                found = WordSearchFilter.filter_queryset(self, request, base, view)
                either |= Q(pk__in=found.values("pk"))
            queryset = queryset.filter(either)
        return queryset

    def get_search_terms(self, request: Request) -> list[str]:
        if self.one is None:
            return list(super().get_search_terms(request))
        # the stub asks for a list; the function splits a string, as DRF itself calls it
        return list(search_smart_split(cast(Any, self.one[1])))

    def get_search_fields(self, view: Any, request: Request) -> list[str]:
        fields = sent_fields(view, request, super().get_search_fields(view, request) or [])
        key = self.one[0] if self.one else request.query_params.get("search_field")
        key = field_of(key or "") or None
        if key is not None:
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
        # one group means "or", two groups "and"; a numbered key (`name~1`, added to a favourite
        # that holds one of its group) is a group of its own
        groups: dict[tuple[int, str], list[Q]] = {}
        for key in dict.fromkeys(request.query_params["filter"].split(",")):  # each once
            name = field_of(key)
            if name not in allowed:
                raise ValidationError({"filter": "Contains an unsupported filter."})
            wanted = to_q(presets[name].domain, mapping, queryset.model)
            groups.setdefault((presets[name].group, key[len(name) :]), []).append(wanted)
        base = queryset
        for first, *more in groups.values():
            if more:  # a subquery each, as for the words of one field: no row twice
                either = Q()
                for wanted in (first, *more):
                    either |= Q(pk__in=base.filter(wanted).values("pk"))
                first = either
            queryset = queryset.filter(first)
        return queryset

    def get_schema_operation_parameters(self, view: Any) -> list[dict[str, Any]]:
        return [
            {
                "name": "filter",
                "in": "query",
                "required": False,
                "schema": {"type": "string"},
                "description": (
                    "Comma-separated server-declared filter keys: those of one group mean or, "
                    "groups mean and."
                ),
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
        records = {
            name: partial(belongs, request.user)
            for name, belongs in getattr(view, "filter_records", {}).items()
        }
        return queryset.filter(condition_query(domain, queryset, mapping, records))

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
