"""Alert rules (an administrator changes the live threshold and severity), maintenance windows
(administrators) and mutes (each person's own) on the generic model API. Who may do what is the
access file; the screens for them are M06-5's."""

from typing import Any

from django.db import models, transaction
from django.db.models import OuterRef, Subquery, Value
from django.db.models.functions import Coalesce
from rest_framework import serializers
from rest_framework.request import Request

from base.accounts.action_serializers import ActionSerializer, actions
from base.accounts.authority import visible_environments, visible_projects
from base.accounts.permission_keys import VIEW_INVENTORY
from base.accounts.scoping import authority_of
from base.audit import services as audit
from base.tenancy.models import Environment, Project
from base.unique_words import rule_sentence
from base.view_engine.model_api import ModelAPI, model_viewset
from monitoring.models import AlertMute, AlertRule, MaintenanceWindow, Metric


def scope_of(row: Any) -> str:
    return (
        f"environment {row.environment_id}" if row.environment_id else f"project {row.project_id}"
    )


def one_scope(attrs: dict[str, Any], instance: Any) -> None:
    """Exactly one of environment and project, counting what an edit leaves unchanged."""
    named = {
        name: attrs[name] if name in attrs else getattr(instance, name, None)
        for name in ("environment", "project")
    }
    if (named["environment"] is None) == (named["project"] is None):
        raise serializers.ValidationError("Name an environment or a project, not both or neither.")


def view_authority(field: serializers.Field[Any, Any, Any, Any]) -> Any:
    """The authority the view scoped the rows with; the trimmer builds a serializer with no view."""
    view, request = field.context.get("view"), field.context.get("request")
    return view.authority if view else authority_of(request) if request else None


class ScopedEnvironmentField(serializers.PrimaryKeyRelatedField[Environment]):
    def get_queryset(self) -> models.QuerySet[Environment]:
        authority = view_authority(self)
        return visible_environments(authority) if authority else Environment.objects.none()


class ScopedProjectField(serializers.PrimaryKeyRelatedField[Project]):
    def get_queryset(self) -> models.QuerySet[Project]:
        authority = view_authority(self)
        return visible_projects(authority) if authority else Project.objects.none()


class AlertRuleSerializer(ActionSerializer[AlertRule]):
    comparator_label = serializers.CharField(source="get_comparator_display", read_only=True)
    opens_when = serializers.CharField(read_only=True)
    threshold_text = serializers.CharField(read_only=True)
    default_threshold_text = serializers.CharField(read_only=True)
    # The name of the metric read; blank for a value SHISO computes, which has no metric record.
    metric_label = serializers.CharField(read_only=True)

    def get_actions(self, obj: AlertRule) -> dict[str, dict[str, Any]]:
        return actions(edit=ALERT_RULE_API.edit(self.authority, obj))

    def update(self, instance: AlertRule, validated_data: dict[str, Any]) -> AlertRule:
        changed = sorted(n for n, v in validated_data.items() if getattr(instance, n) != v)
        with transaction.atomic():
            rule = super().update(instance, validated_data)
            if changed:
                audit.record(
                    self.context["request"].user,
                    "monitoring.alert_rule_changed",
                    rule,
                    detail={"event_type": rule.event_type, "fields": ",".join(changed)},
                )
        return rule

    class Meta:
        model = AlertRule
        fields = [
            "id", "event_type", "label", "metric", "comparator", "comparator_label",
            "metric_label", "threshold", "threshold_text", "unit", "opens_when",
            "default_threshold",
            "default_threshold_text", "severity", "default_severity",
            "failed_samples", "good_samples", "holdable", "actions",
        ]  # fmt: skip
        read_only_fields = [f for f in fields if f not in ("threshold", "severity")]


class MaintenanceWindowSerializer(ActionSerializer[MaintenanceWindow]):
    environment_name = serializers.CharField(
        source="environment.name", read_only=True, default=None
    )
    project_name = serializers.CharField(source="project.name", read_only=True, default=None)

    def get_actions(self, obj: MaintenanceWindow) -> dict[str, dict[str, Any]]:
        return actions(
            edit=MAINTENANCE_WINDOW_API.edit(self.authority, obj),
            delete=MAINTENANCE_WINDOW_API.delete(self.authority, obj),
        )

    environment = ScopedEnvironmentField(
        queryset=Environment.objects.none(), required=False, allow_null=True
    )
    project = ScopedProjectField(queryset=Project.objects.none(), required=False, allow_null=True)
    created_by = serializers.HiddenField(default=serializers.CurrentUserDefault())

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        one_scope(attrs, self.instance)
        starts = attrs.get("starts_at", getattr(self.instance, "starts_at", None))
        ends = attrs.get("ends_at", getattr(self.instance, "ends_at", None))
        if starts and ends and ends <= starts:
            raise serializers.ValidationError({"ends_at": "The end must be after the start."})
        if self.instance:
            attrs.pop("created_by", None)  # the creator stays
        return attrs

    def create(self, validated_data: dict[str, Any]) -> MaintenanceWindow:
        with transaction.atomic():
            window = super().create(validated_data)
            audit.record(
                self.context["request"].user,
                "monitoring.maintenance_window_created",
                window,
                detail={
                    "scope": scope_of(window),
                    "starts_at": window.starts_at.isoformat(),
                    "ends_at": window.ends_at.isoformat(),
                    "reason": window.reason,
                },
            )
        return window

    def update(
        self, instance: MaintenanceWindow, validated_data: dict[str, Any]
    ) -> MaintenanceWindow:
        changed = sorted(n for n, v in validated_data.items() if getattr(instance, n) != v)
        with transaction.atomic():
            window = super().update(instance, validated_data)
            audit.record(
                self.context["request"].user,
                "monitoring.maintenance_window_edited",
                window,
                detail={"scope": scope_of(window), "fields": ",".join(changed)},
            )
        return window

    class Meta:
        model = MaintenanceWindow
        fields = [
            "id", "environment", "environment_name", "project", "project_name", "starts_at",
            "ends_at", "reason", "created_by", "actions",
        ]  # fmt: skip
        # not the other way: a time sent along would lose its seconds
        judged_with = {
            "starts_at": ["environment", "project"],
            "ends_at": ["environment", "project"],
        }


class AlertMuteSerializer(serializers.ModelSerializer[AlertMute]):
    environment = ScopedEnvironmentField(
        queryset=Environment.objects.none(), required=False, allow_null=True
    )
    project = ScopedProjectField(queryset=Project.objects.none(), required=False, allow_null=True)
    user = serializers.HiddenField(default=serializers.CurrentUserDefault())  # always the caller

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        one_scope(attrs, self.instance)
        scope = {n: attrs.get(n) for n in ("environment", "project")}
        if AlertMute.objects.filter(user=attrs["user"], **scope).exists():
            name = next(n for n, value in scope.items() if value)
            words = rule_sentence(AlertMute, f"alertmute_user_{name}_uniq")
            raise serializers.ValidationError(words)
        return attrs

    def create(self, validated_data: dict[str, Any]) -> AlertMute:
        with transaction.atomic():
            mute = super().create(validated_data)
            audit.record(
                self.context["request"].user,
                "monitoring.alert_mute_set",
                mute,
                detail={"scope": scope_of(mute)},
            )
        return mute

    class Meta:
        model = AlertMute
        fields = ["id", "environment", "project", "user"]
        # DRF would make `project` required for the conditional unique constraints;
        # validate() covers it.
        validators: list[Any] = []


def audited_delete(self: Any, instance: MaintenanceWindow) -> None:
    request: Request = self.request
    detail = {
        "scope": scope_of(instance),
        "starts_at": instance.starts_at.isoformat(),
        "ends_at": instance.ends_at.isoformat(),
    }
    with transaction.atomic():
        audit.record(request.user, "monitoring.maintenance_window_deleted", instance, detail=detail)  # type: ignore[arg-type]
        instance.delete()


ALERT_RULE_API = ModelAPI(
    model="monitoring.AlertRule",
    no_new="Alert rules come with SHISO and its modules. Open one to change it.",
    list_serializer=AlertRuleSerializer,
    detail_serializer=AlertRuleSerializer,
    patch_only=True,
    creates=False,
    grouped=False,
    retired=(),
    filter_text={"severity": "severity"},
    prepare=lambda rows, ctx, action: rows.annotate(
        metric_label=Coalesce(
            Subquery(Metric.objects.filter(key=OuterRef("metric")).values("label")[:1]), Value("")
        )
    ),
    ordering=("event_type",),
    ordering_fields=("id", "event_type"),
    search_fields=("event_type", "label"),
)
MAINTENANCE_WINDOW_API = ModelAPI(
    model="monitoring.MaintenanceWindow",
    list_serializer=MaintenanceWindowSerializer,
    detail_serializer=MaintenanceWindowSerializer,
    capability=VIEW_INVENTORY,
    grouped=False,
    retired=(),
    prepare=lambda rows, ctx, action: rows.select_related("environment", "project"),
    filter_params={"environment": "environment_id", "project": "project_id"},
    ordering=("-starts_at", "-id"),
    ordering_fields=("id", "starts_at", "ends_at"),
    search_fields=("reason", "environment__name", "project__name"),
)
ALERT_MUTE_API = ModelAPI(
    model="monitoring.AlertMute",
    list_serializer=AlertMuteSerializer,
    detail_serializer=AlertMuteSerializer,
    delete_only=True,  # a mute is set or removed, never edited
    capability=VIEW_INVENTORY,
    declared=False,
    grouped=False,
    ordering_fields=("id",),
)
AlertRuleViewSet = model_viewset(ALERT_RULE_API)
MaintenanceWindowViewSet = model_viewset(MAINTENANCE_WINDOW_API, perform_destroy=audited_delete)
AlertMuteViewSet = model_viewset(ALERT_MUTE_API, standalone=True)
