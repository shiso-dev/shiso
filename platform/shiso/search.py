"""Global search reuses list querysets and search declarations, including their authority. Which
kinds there are comes from the modules (`SEARCH` in their `shell.py`)."""

from typing import Any

from drf_spectacular.utils import extend_schema, extend_schema_field
from rest_framework import serializers
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle
from rest_framework.views import APIView

from base import shell_parts
from base.accounts.list_permissions import may_read
from base.accounts.scoping import authority_of
from base.configuration.values import settings_value
from base.view_engine.filters import WordSearchFilter, sent_fields
from base.view_engine.registry import declarations

SEARCH = shell_parts.load().search
KINDS = tuple((search.kind, search.route, search.viewset) for search in SEARCH)


class SearchThrottle(UserRateThrottle):
    """Global search's rate limit, read from base.search_rate_per_minute on every request."""

    scope = "global_search"

    def get_rate(self) -> str:
        return f"{settings_value('base.search_rate_per_minute')}/min"


class GlobalSearchFilter(WordSearchFilter):
    """The list's own search. What only this search reads stays; a column of the list that the
    person is not sent is not searched."""

    search_param = "q"

    def get_search_fields(self, view: Any, request: Request) -> list[str]:
        declared = declarations()[view.ui_model].list.search
        hidden = set(declared) - set(sent_fields(view, request, declared))
        return [field for field in view.search_fields if field not in hidden]


@extend_schema_field({"oneOf": [{"type": "integer"}, {"type": "string", "format": "uuid"}]})
class SearchIdField(serializers.JSONField):
    pass


class SearchHitSerializer(serializers.Serializer[Any]):
    kind = serializers.ChoiceField(choices=[kind for kind, _, _ in KINDS])
    id = SearchIdField()
    label = serializers.CharField()  # type: ignore[assignment]
    context = serializers.CharField(allow_blank=True)  # type: ignore[assignment]
    route = serializers.CharField()


class SearchResponseSerializer(serializers.Serializer[Any]):
    results = SearchHitSerializer(many=True)


class SearchQuerySerializer(serializers.Serializer[Any]):
    q = serializers.CharField(min_length=2)


def _hit(search: shell_parts.SearchKind, obj: Any, label: str) -> dict[str, Any]:
    return {
        "kind": search.kind,
        "id": str(obj.pk) if search.text_id else obj.pk,
        "label": label,
        "context": search.context(obj) if search.context else "",
        "route": search.address(obj) if search.address else f"/{search.route}/{obj.pk}",
    }


class SearchView(APIView):
    throttle_classes = [SearchThrottle]

    @extend_schema(parameters=[SearchQuerySerializer], responses=SearchResponseSerializer)
    def get(self, request: Request) -> Response:
        query = SearchQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        hits = []
        for search in SEARCH:
            view = search.viewset(request=request, kwargs={}, action="list")
            if not may_read(request, search.viewset):
                continue
            qs = view.get_queryset()
            if search.openable:  # a hit must open: the list may hold rows without a page
                qs = search.openable(authority_of(request), qs)
            if search.related:
                qs = qs.select_related(*search.related)
            qs = GlobalSearchFilter().filter_queryset(request, qs, view)
            found = list(qs.order_by(*view.ordering, "pk")[:10])
            names = (
                search.labels(request, found)
                if search.labels
                else [search.label(obj) for obj in found]
            )
            hits += [_hit(search, obj, name) for obj, name in zip(found, names, strict=True)]
        return Response({"results": hits})
