"""Incidents on the generic model API: a read-only list, and one action, Acknowledge. Who sees an
incident is the record rule of `security/monitoring_incident_security.xml`; who may acknowledge is
the `take_over_incidents` row of the access file."""

from functools import cached_property, reduce
from operator import or_
from typing import Any

from django.db.models import F, QuerySet
from drf_spectacular.utils import extend_schema_field, inline_serializer
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.request import Request

from base.accounts import action_reasons as reasons
from base.accounts.action_serializers import ActionSerializer, actions
from base.accounts.authority import AuthorityContext
from base.accounts.list_permissions import list_view
from base.accounts.permission_keys import VIEW_INVENTORY
from base.accounts.read_api import display_name, shown_name
from base.accounts.scoping import Conflict, authority_of
from base.view_engine.looks import Look, look
from base.view_engine.model_api import ModelAction, ModelAPI, model_viewset
from fleet.operations.api import OperationViewSet
from fleet.operations.models import Operation, OperationTarget
from fleet.shell import operation_names
from monitoring import incidents
from monitoring.models import Incident
from monitoring.permission_keys import TAKE_OVER_INCIDENTS
from monitoring.readings import MINUTE, counted_by

NOT_TAKEN = "Nobody has taken this yet."
NOTE: dict[str, Any] = {
    "blank": "Write 1 to 500 characters.",
    "max_length": "Write 1 to 500 characters.",
}


class AcknowledgeBody(serializers.Serializer[Any]):
    note = serializers.CharField(max_length=500, error_messages=NOTE)


def names_permission(incident: Any) -> str | None:
    """What somebody without the permission reads on an open incident; on others nothing is said."""
    if incident.state != Incident.State.OPEN:
        return None
    return reasons.missing(TAKE_OVER_INCIDENTS, "acknowledge this")


def judge_acknowledge(ctx: AuthorityContext, incident: Any) -> str | None:
    """`ctx` is the person's `take_over_incidents` authority: it must cover the incident's own
    client."""
    if not (ctx.is_administrator or incident.environment_id in ctx.environment_ids):
        return names_permission(incident) or reasons.not_allowed("write", "monitoring.Incident")
    return None if incident.state == Incident.State.OPEN else incidents.NOT_OPEN


def take_over_context(user: object) -> AuthorityContext:
    return AuthorityContext.for_user(user, TAKE_OVER_INCIDENTS)


def check_acknowledge(ctx: AuthorityContext, incident: Any) -> str | None:
    return judge_acknowledge(take_over_context(ctx.user()), incident)


def counted_operations(request: Request, found: list[Incident]) -> dict[int, list[Any]]:
    """The failed operations that each "operation failed" incident counted, the newest first, of
    those the person sees. One that somebody dealt with, or that a later run ended, stays."""
    rows: dict[int, dict[str, Any]] = {
        incident.pk: {
            "environment_id": incident.environment_id,
            "opened_at": incident.opened_at,
            "last_seen_at": incident.last_seen_at,
        }
        for incident in found
        if incident.rule.metric == "operation.failed" and incident.environment_id is not None
    }
    view = list_view(request, OperationViewSet) if rows else None
    if view is None:
        return {}
    wanted = reduce(or_, (counted_by(row) for row in rows.values()))
    failed = Operation.objects.filter(wanted, state=Operation.State.FAILED)
    seen = list(view.get_queryset().filter(pk__in=failed.values("pk")).order_by("-updated_at"))
    targets = set(
        OperationTarget.objects.filter(operation__in=seen).values_list(
            "operation_id", "target_environment_id"
        )
    )
    counted = {
        pk: [
            operation
            for operation in seen
            if (operation.pk, row["environment_id"]) in targets
            and row["opened_at"] <= operation.updated_at < row["last_seen_at"] + MINUTE
        ]
        for pk, row in rows.items()
    }
    return {pk: operations for pk, operations in counted.items() if operations}


def run_acknowledge(request: Request, incident: Incident, data: dict[str, Any]) -> dict[str, Any]:
    fresh = Incident.objects.select_for_update().select_related("rule").get(pk=incident.pk)
    # again on the locked row: the right or the state may have gone meanwhile
    if reason := judge_acknowledge(take_over_context(request.user), fresh):
        if isinstance(reason, reasons.NotAllowed):
            raise PermissionDenied(reason)
        raise Conflict(reason)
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
    acknowledged_by_name = serializers.SerializerMethodField()
    not_taken = serializers.SerializerMethodField()
    severity_look = serializers.SerializerMethodField()
    title = serializers.SerializerMethodField()

    @extend_schema_field(serializers.CharField(allow_null=True))
    def get_acknowledged_by_name(self, obj: Incident) -> str | None:
        return display_name(obj.acknowledged_by) if obj.acknowledged_by else None

    @extend_schema_field(serializers.CharField(allow_null=True))
    def get_not_taken(self, obj: Incident) -> str | None:
        return NOT_TAKEN if obj.state == Incident.State.OPEN else None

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
    def taking_over(self) -> AuthorityContext:
        return authority_of(self.context["request"], TAKE_OVER_INCIDENTS, fresh_in_writes=True)

    def get_actions(self, obj: Incident) -> dict[str, dict[str, Any]]:
        return actions(acknowledge=judge_acknowledge(self.taking_over, obj))

    class Meta:
        model = Incident
        fields = [
            "id", "event_type", "event_label", "state", "severity", "subject", "count",
            "opened_at", "last_seen_at", "environment", "environment_name", "project",
            "project_name", "client", "client_name", "host", "host_name", "acknowledged_by_name",
            "acknowledged_at", "acknowledged_note", "recovered_at", "during_maintenance", "actions",
            "severity_look", "title", "not_taken",
        ]  # fmt: skip
        read_only_fields = fields


class IncidentDetailSerializer(IncidentSerializer):
    """The page of one incident also leads to what failed; a list would ask once for each row."""

    operations = serializers.SerializerMethodField()

    @extend_schema_field(
        inline_serializer(
            "IncidentOperation",
            fields={"name": serializers.CharField(), "href": serializers.CharField()},
            many=True,
            allow_null=True,
        )
    )
    def get_operations(self, obj: Incident) -> list[dict[str, str]] | None:
        request = self.context["request"]
        found = counted_operations(request, [obj]).get(obj.pk, [])
        names = operation_names(request, found)
        return [
            {"name": name, "href": f"/operations/{operation.pk}"}
            for operation, name in zip(found, names, strict=True)
        ] or None

    class Meta(IncidentSerializer.Meta):
        fields = [*IncidentSerializer.Meta.fields, "operations"]
        read_only_fields = fields


def prepare(
    rows: QuerySet[Incident], ctx: AuthorityContext, action: str | None
) -> QuerySet[Incident]:
    # the search looks only in fields the rows show, so the kind's words go by the field's own name
    return (
        rows.select_related(
            "rule", "environment__project", "environment__client", "host", "acknowledged_by"
        )
        .annotate(
            event_label=F("rule__label"),
            acknowledged_by_name=shown_name("acknowledged_by__"),
        )
        .order_by("worst", "-id")
    )


INCIDENT_API = ModelAPI(
    model="monitoring.Incident",
    no_new="SHISO opens an incident when the condition of an alert rule is met.",
    prepare=prepare,
    list_serializer=IncidentSerializer,
    detail_serializer=IncidentDetailSerializer,
    read_only=True,
    capability=VIEW_INVENTORY,
    actions=(
        ModelAction(
            key="acknowledge",
            missing=names_permission,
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
    search_fields=(
        "subject",
        "event_label",
        "rule__event_type",
        "environment__client__name",
        "acknowledged_by_name",
    ),
)
IncidentViewSet = model_viewset(INCIDENT_API)
