"""Incidents on the generic model API: a read-only list, and one action, Acknowledge. Who sees an
incident is the record rule of `security/monitoring_incident_security.xml`; who may acknowledge is
the `receive_alerts` row of the access file."""

from functools import cached_property
from typing import Any

from django.db.models import F, QuerySet
from drf_spectacular.utils import extend_schema_field, inline_serializer
from rest_framework import serializers
from rest_framework.request import Request

from base.accounts import action_reasons as reasons
from base.accounts.action_serializers import ActionSerializer, actions
from base.accounts.authority import AuthorityContext
from base.accounts.permission_keys import VIEW_INVENTORY
from base.accounts.scoping import authority_of
from base.view_engine.looks import Look, look
from base.view_engine.model_api import ModelAction, ModelAPI, model_viewset
from monitoring import incidents
from monitoring.models import Incident
from monitoring.permission_keys import RECEIVE_ALERTS

NOTE: dict[str, Any] = {
    "blank": "Write 1 to 500 characters.",
    "max_length": "Write 1 to 500 characters.",
}


class AcknowledgeBody(serializers.Serializer[Any]):
    note = serializers.CharField(max_length=500, error_messages=NOTE)


def judge_acknowledge(ctx: AuthorityContext, incident: Any) -> str | None:
    """`ctx` is the person's `receive_alerts` authority: it must cover the incident's own client."""
    if not (ctx.is_administrator or incident.environment_id in ctx.environment_ids):
        return reasons.not_allowed("write", "monitoring.Incident")
    return None if incident.state == Incident.State.OPEN else incidents.NOT_OPEN


def receive_context(user: object) -> AuthorityContext:
    return AuthorityContext.for_user(user, RECEIVE_ALERTS)


def check_acknowledge(ctx: AuthorityContext, incident: Any) -> str | None:
    return judge_acknowledge(receive_context(ctx.user()), incident)


def run_acknowledge(request: Request, incident: Incident, data: dict[str, Any]) -> dict[str, Any]:
    fresh = Incident.objects.select_for_update().select_related("rule").get(pk=incident.pk)
    return {"state": incidents.acknowledge(request.user, fresh, data["note"]).state}  # type: ignore[arg-type]


class IncidentSerializer(ActionSerializer[Incident]):
    event_type = serializers.CharField(source="rule.event_type", read_only=True)
    event_label = serializers.CharField(source="rule.label", read_only=True)
    environment_name = serializers.CharField(
        source="environment.name", read_only=True, allow_null=True
    )
    project = serializers.IntegerField(
        source="environment.project_id", read_only=True, allow_null=True
    )
    project_name = serializers.CharField(
        source="environment.project.name", read_only=True, allow_null=True
    )
    client = serializers.IntegerField(
        source="environment.client_id", read_only=True, allow_null=True
    )
    client_name = serializers.CharField(
        source="environment.client.name", read_only=True, allow_null=True
    )
    host_name = serializers.CharField(source="host.name", read_only=True, allow_null=True)
    acknowledged_by_name = serializers.CharField(
        source="acknowledged_by.username", read_only=True, allow_null=True
    )
    severity_look = serializers.SerializerMethodField()
    title = serializers.SerializerMethodField()

    def get_title(self, obj: Incident) -> str:
        """What is wrong and where. The page shows the project before it, so a place that already
        starts with the project's name gives that start up."""
        place = obj.subject
        if obj.environment:
            place = place.removeprefix(f"{obj.environment.project.name} / ")
        return f"{obj.rule.label} on {place}"

    @extend_schema_field(
        inline_serializer(
            "IncidentSeverityLook",
            fields={key: serializers.CharField() for key in ("label", "tone", "icon")},
            allow_null=True,
        )
    )
    def get_severity_look(self, obj: Incident) -> Look | None:
        """A recovered incident keeps its severity's word and loses its colour."""
        if obj.state != Incident.State.RECOVERED:
            return None
        return {**look("monitoring.Incident", "severity", obj.severity), "tone": "neutral"}

    @cached_property
    def receiving(self) -> AuthorityContext:
        return authority_of(self.context["request"], RECEIVE_ALERTS, fresh_in_writes=True)

    def get_actions(self, obj: Incident) -> dict[str, dict[str, Any]]:
        return actions(acknowledge=judge_acknowledge(self.receiving, obj))

    class Meta:
        model = Incident
        fields = [
            "id", "event_type", "event_label", "state", "severity", "subject", "count",
            "opened_at", "last_seen_at", "environment", "environment_name", "project",
            "project_name", "client", "client_name", "host", "host_name", "acknowledged_by_name",
            "acknowledged_at", "acknowledged_note", "recovered_at", "during_maintenance", "actions",
            "severity_look", "title",
        ]  # fmt: skip
        read_only_fields = fields


def prepare(
    rows: QuerySet[Incident], ctx: AuthorityContext, action: str | None
) -> QuerySet[Incident]:
    # the search looks only in fields the rows show, so the kind's words go by the field's own name
    return (
        rows.select_related(
            "rule", "environment__project", "environment__client", "host", "acknowledged_by"
        )
        .annotate(event_label=F("rule__label"))
        .order_by("worst", "-id")
    )


INCIDENT_API = ModelAPI(
    model="monitoring.Incident",
    no_new="SHISO opens an incident when the condition of an alert rule is met.",
    prepare=prepare,
    list_serializer=IncidentSerializer,
    detail_serializer=IncidentSerializer,
    read_only=True,
    capability=VIEW_INVENTORY,
    actions=(
        ModelAction(
            key="acknowledge",
            check=check_acknowledge,
            run=run_acknowledge,
            arguments=AcknowledgeBody,
        ),
    ),
    filter_params={
        "environment": "environment_id",
        "project": "environment__project_id",
        "client": "environment__client_id",
        "host": "host_id",
    },
    filter_text={
        "state": "state",
        "severity": "severity",
        "event_type": "rule__event_type",
    },
    ordering=("worst", "-id"),
    ordering_fields=("id", "state", "severity", "worst", "count", "opened_at", "last_seen_at"),
    search_fields=("subject", "event_label", "rule__event_type", "environment__client__name"),
)
IncidentViewSet = model_viewset(INCIDENT_API)
