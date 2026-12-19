"""Settings > Audit log: administrators read audit events (decision 0170 point 8). Read only: there
is no create, edit or delete route, and the runtime database role cannot change an event anyway."""

import json

from django.db.models import QuerySet
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from base.accounts.action_serializers import ActionSerializer
from base.accounts.authority import AuthorityContext
from base.audit.models import AuditEvent
from base.audit.redaction import scrub_document
from base.view_engine.model_api import ModelAPI, model_viewset


class AuditEventListSerializer(ActionSerializer[AuditEvent]):
    actor_name = serializers.SerializerMethodField()

    class Meta:
        model = AuditEvent
        fields = [
            "id",
            "occurred_at",
            "actor_name",
            "action",
            "target_type",
            "target_id",
            "outcome",
        ]
        read_only_fields = fields

    def get_actor_name(self, obj: AuditEvent) -> str:
        return obj.actor.username if obj.actor else "System"


class AuditEventSerializer(AuditEventListSerializer):
    detail = serializers.SerializerMethodField()

    class Meta(AuditEventListSerializer.Meta):
        fields = [
            *AuditEventListSerializer.Meta.fields,
            "correlation_id",
            "policy_revision",
            "detail",
        ]
        read_only_fields = fields

    @extend_schema_field(serializers.JSONField())
    def get_detail(self, obj: AuditEvent) -> str:
        # Scrubbed again on read, so a row written before a key was kept stays safe to show.
        return json.dumps(scrub_document(obj.detail), indent=2, sort_keys=True)


def prepare_events(
    queryset: QuerySet[AuditEvent], ctx: AuthorityContext, action: str | None
) -> QuerySet[AuditEvent]:
    return queryset.select_related("actor")


# Who may read is `security/ir.model.access.csv` (administrators only); no row grants a write.
AUDIT_EVENT_API = ModelAPI(
    model="audit.AuditEvent",
    read_only=True,
    prepare=prepare_events,
    list_serializer=AuditEventListSerializer,
    detail_serializer=AuditEventSerializer,
    grouped=False,
    filter_text={
        "actor_name": "actor__username",
        "action": "action",
        "target_type": "target_type",
        "target_id": "target_id",
        "outcome": "outcome",
        "occurred_at": "occurred_at",
    },
    ordering=("-occurred_at", "-id"),
    ordering_fields=("id", "occurred_at", "action", "outcome"),
    search_fields=("action", "target_type", "target_id"),
)
AuditEventViewSet = model_viewset(AUDIT_EVENT_API)
