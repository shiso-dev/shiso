"""Administrator read of one operation's audit history, including retained events."""

from typing import Any

from django.db.models import Q, QuerySet
from django.shortcuts import get_object_or_404
from rest_framework import serializers

from base.accounts.api import IsAdministrator
from base.accounts.list_views import ListAPIView
from base.audit.models import AuditEvent
from base.audit.redaction import scrub_audit_detail
from fleet.operations.models import Operation


class OperationAuditSerializer(serializers.ModelSerializer[AuditEvent]):
    actor_display_name = serializers.SerializerMethodField()
    detail = serializers.SerializerMethodField()

    class Meta:
        model = AuditEvent
        fields = ["id", "occurred_at", "actor_display_name", "action", "outcome", "detail"]
        read_only_fields = fields

    def get_actor_display_name(self, obj: AuditEvent) -> str:
        return (obj.actor.get_full_name() or obj.actor.username) if obj.actor else "System"

    def get_detail(self, obj: AuditEvent) -> dict[str, Any]:
        return dict(scrub_audit_detail(obj.detail))


class OperationAuditView(ListAPIView):
    permission_classes = [IsAdministrator]
    serializer_class = OperationAuditSerializer
    ordering = ("-id",)
    ordering_fields = ("id", "occurred_at")
    search_fields = ("action", "outcome")

    def get_queryset(self) -> QuerySet[AuditEvent]:
        if getattr(self, "swagger_fake_view", False):
            return AuditEvent.objects.none()
        operation = get_object_or_404(Operation, pk=self.kwargs["pk"])
        events = Q(correlation_id=str(operation.pk))
        for target_type, ids in operation.audit_targets():
            events |= Q(target_type=target_type, target_id__in=ids)
        return AuditEvent.objects.filter(events).select_related("actor")
