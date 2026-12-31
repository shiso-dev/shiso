"""Settings > Audit log: administrators read audit events (decision 0170 point 8). Read only: there
is no create, edit or delete route, and the runtime database role cannot change an event anyway."""

from functools import cached_property
from typing import Any

from django.db.models import Q, QuerySet
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from rest_framework.request import Request

from base.accounts.action_serializers import ActionSerializer
from base.accounts.authority import AuthorityContext
from base.audit.models import AuditEvent
from base.audit.redaction import scrub_audit_detail
from base.audit.targets import describe, type_label, type_words
from base.view_engine.filters import keys_named
from base.view_engine.model_api import ModelAPI, model_viewset


class AuditEventListSerializer(ActionSerializer[AuditEvent]):
    actor_name = serializers.SerializerMethodField()
    target_type_label = serializers.SerializerMethodField()
    target = serializers.SerializerMethodField()

    class Meta:
        model = AuditEvent
        fields = [
            "id",
            "occurred_at",
            "actor_name",
            "action",
            "target_type",
            "target_id",
            "target_type_label",
            "target",
            "outcome",
        ]
        read_only_fields = fields

    def get_actor_name(self, obj: AuditEvent) -> str:
        return obj.actor.username if obj.actor else "System"

    def get_target_type_label(self, obj: AuditEvent) -> str:
        return type_label(obj.target_type)

    @cached_property
    def described(self) -> dict[tuple[str, str], dict[str, str]]:
        rows: Any = self.parent.instance if self.parent else [self.instance]
        return describe(rows, self.context["request"])

    @extend_schema_field(serializers.JSONField(allow_null=True))
    def get_target(self, obj: AuditEvent) -> list[dict[str, str]] | None:
        """For the `reference` widget: the name and link, or the bare id as text."""
        if not obj.target_id:
            return None
        key = obj.target_type, obj.target_id
        return [self.described.get(key) or {"name": obj.target_id}]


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
    def get_detail(self, obj: AuditEvent) -> Any:
        # Scrubbed again on read, so a row written before a key was kept stays safe to show.
        return scrub_audit_detail(obj.detail)


def prepare_events(
    queryset: QuerySet[AuditEvent], ctx: AuthorityContext, action: str | None
) -> QuerySet[AuditEvent]:
    return queryset.select_related("actor")


# Who may read is `security/ir.model.access.csv` (administrators only); no row grants a write.
def _actor_holds(request: Request, word: str) -> Q:
    named = Q(actor__username__icontains=word)
    return named | Q(actor=None) if keys_named(word, {True: "System"}) else named


AUDIT_EVENT_API = ModelAPI(
    model="audit.AuditEvent",
    no_new="SHISO writes the audit log itself, as things happen.",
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
    search_fields=("action", "actor_name", "target_type_label", "target_type", "target_id"),
    search_words={"actor_name": _actor_holds, "target_type_label": type_words("target_type")},
)
AuditEventViewSet = model_viewset(AUDIT_EVENT_API)
