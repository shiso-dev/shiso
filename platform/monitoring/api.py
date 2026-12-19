"""`GET /api/v1/monitoring/series/`: one metric of one environment or server over a range."""

from django.db.models import QuerySet
from django.http import Http404
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema, inline_serializer
from rest_framework import serializers
from rest_framework.exceptions import NotFound
from rest_framework.request import Request
from rest_framework.response import Response

from base.accounts.authority import AuthorityContext, visible_environments
from base.accounts.scoping import ScopedViewSet
from base.tenancy.models import Environment
from base.view_engine import access
from fleet.agents.models import Agent
from monitoring import catalogue, series
from monitoring.ingest import environment_uuid
from monitoring.models import Metric, ProbeSlot
from monitoring.models.metric import SubjectKind

POINT = inline_serializer(
    "SeriesPoint",
    {"at": serializers.DateTimeField(), "value": serializers.FloatField(allow_null=True)},
    many=True,
)


class SeriesView(ScopedViewSet):
    def scoped_queryset(self, ctx: AuthorityContext) -> QuerySet[Environment]:
        return visible_environments(ctx)

    @extend_schema(
        parameters=[
            OpenApiParameter("subject", str, description="`environment:<id>` or `host:<id>`"),
            OpenApiParameter("metric", str, description="`<probe id>.<name>` or `host.<name>`"),
            OpenApiParameter("range", str, enum=list(series.RANGES)),
        ],
        responses=inline_serializer("Series", {"points": POINT}),
    )
    def retrieve(self, request: Request) -> Response:
        span = series.RANGES.get(request.query_params.get("range", ""))
        subject = request.query_params.get("subject", "")
        metric = request.query_params.get("metric", "")
        if span is None or ":" not in subject or "." not in metric:
            raise NotFound("Give subject (kind:id), metric and range (6h, 24h, 7d, 90d).")
        kind, _, key = subject.partition(":")
        target = self.target(kind, key, metric)
        return Response({"points": series.points(target, span, timezone.now())})

    def target(self, kind: str, key: str, metric: str) -> series.Target:
        """The subject's rows and the metric's array position, after the scope check: what the
        caller may not see is a 404, as on the environment page."""
        if not key.isdecimal():
            raise Http404
        if kind == "environment":
            if not self.get_queryset().filter(pk=int(key)).exists():
                raise Http404
            probe, _, name = metric.partition(".")
            slot = ProbeSlot.objects.filter(environment_id=int(key), probe_id=probe).first()
            found = Metric.objects.filter(
                key=f"probe.{name}", subject_kind=SubjectKind.ENVIRONMENT, layout=catalogue.LAYOUT
            ).first()
            if slot is None or found is None:
                raise Http404
            width = catalogue.width(SubjectKind.ENVIRONMENT)
            return series.Target(
                SubjectKind.ENVIRONMENT,
                [environment_uuid(int(key))],
                slot.slot * width + found.position,
            )
        if kind == "host":
            rows = access.load()  # as the model API: read on servers, then the scoped rows
            if (
                rows.refusal("agents.Host", "read", self.authority)
                or not rows.scoped("agents.Host", self.authority).filter(pk=int(key)).exists()
            ):
                raise Http404
            found = Metric.objects.filter(
                key=metric, subject_kind=SubjectKind.HOST, layout=catalogue.LAYOUT
            ).first()
            if found is None:
                raise Http404
            agents = list(Agent.objects.filter(host_id=int(key)).values_list("pk", flat=True))
            return series.Target(SubjectKind.HOST, agents, found.position)
        raise Http404
