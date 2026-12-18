"""Global search reuses list querysets and search declarations, including their authority."""

from typing import Any

from drf_spectacular.utils import extend_schema, extend_schema_field
from rest_framework import serializers
from rest_framework.filters import SearchFilter
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle
from rest_framework.views import APIView

from base.accounts.list_permissions import may_read
from base.configuration.values import settings_value
from base.tenancy.api import ClientViewSet, EnvironmentViewSet, ProjectViewSet
from discovery.api import ResourceViewSet
from fleet.agents.api import HostViewSet
from fleet.operations.api import OperationViewSet

KINDS = (
    ("client", "clients", ClientViewSet),
    ("project", "projects", ProjectViewSet),
    ("environment", "environments", EnvironmentViewSet),
    ("host", "hosts", HostViewSet),
    ("resource", "resources", ResourceViewSet),
    ("operation", "operations", OperationViewSet),
)


class SearchThrottle(UserRateThrottle):
    """Global search's rate limit, read from base.search_rate_per_minute on every request."""

    scope = "global_search"

    def get_rate(self) -> str:
        return f"{settings_value('base.search_rate_per_minute')}/min"


class GlobalSearchFilter(SearchFilter):
    search_param = "q"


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


class SearchView(APIView):
    throttle_classes = [SearchThrottle]

    @extend_schema(parameters=[SearchQuerySerializer], responses=SearchResponseSerializer)
    def get(self, request: Request) -> Response:
        query = SearchQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        hits = []
        for kind, route, view_class in KINDS:
            view = view_class(request=request, kwargs={}, action="list")
            if not may_read(request, view_class):
                continue
            qs = view.get_queryset()
            if kind == "project":
                qs = qs.select_related("client")
            elif kind == "environment":
                qs = qs.select_related("project", "client")
            qs = GlobalSearchFilter().filter_queryset(request, qs, view)
            for obj in qs.order_by(*view.ordering, "pk")[:10]:
                context = ""
                if kind == "project":
                    context = obj.client.name
                elif kind == "environment":
                    context = f"{obj.project.name} · {obj.client.name}"
                elif kind == "operation":
                    context = obj.state
                hits.append(
                    {
                        "kind": kind,
                        "id": str(obj.pk) if kind == "operation" else obj.pk,
                        "label": obj.action_type if kind == "operation" else obj.name,
                        "context": context,
                        # An environment opens inside its project's workspace.
                        "route": f"/projects/{obj.project_id}?view=workspace&child={obj.pk}"
                        if kind == "environment"
                        else f"/{route}/{obj.pk}",
                    }
                )
        return Response({"results": hits})
