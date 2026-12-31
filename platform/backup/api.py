"""Backups on the generic model API: read only. "Back up" is an operation
(`backup.backup.take`); who sees a backup is the record rule of
`security/backup_backup_security.xml`."""

from typing import Any

from django.db.models import QuerySet
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from backup import actions, services, texts
from backup.models import Backup, BackupCopy
from base.accounts.action_serializers import ActionSerializer
from base.accounts.authority import AuthorityContext
from base.accounts.permission_keys import VIEW_INVENTORY
from base.view_engine.model_api import ModelAPI, model_viewset
from fleet.operations.models import Operation


class CopySerializer(serializers.ModelSerializer[BackupCopy]):
    """One backup on one destination. It says nothing of the store."""

    destination_name = serializers.CharField(source="destination.name", read_only=True)
    state_label = serializers.CharField(source="get_state_display", read_only=True)
    text = serializers.SerializerMethodField()

    def get_text(self, obj: BackupCopy) -> str:
        if obj.state == BackupCopy.State.FAILED:
            sentence = texts.SEND_ERRORS.get(obj.error, texts.SEND_ERRORS["failed"])
            return texts.CODES.get(obj.code, sentence)
        if obj.state == BackupCopy.State.WAITING and obj.error:
            if obj.error == "restic_missing":
                return texts.COPY_RETRY
            return texts.SEND_ERRORS.get(obj.error, texts.SEND_ERRORS["failed"]) + texts.AGAIN
        unseen = obj.seen_at is None and obj.destination.kind != "local"
        if obj.state == BackupCopy.State.STORED and unseen:
            return texts.AS_SAID
        return {
            BackupCopy.State.WAITING: texts.COPY_WAITING,
            BackupCopy.State.SENDING: texts.COPY_SENDING,
            BackupCopy.State.STORED: texts.STORED,
            BackupCopy.State.MISSING: texts.COPY_MISSING,
        }.get(BackupCopy.State(obj.state), texts.COPY_UNHEARD)

    class Meta:
        model = BackupCopy
        fields = [
            "destination", "destination_name", "state", "state_label", "text", "checked_at",
            "operation",
        ]  # fmt: skip
        read_only_fields = fields


class BackupSerializer(ActionSerializer[Backup]):
    state_label = serializers.CharField(source="get_state_display", read_only=True)
    project = serializers.IntegerField(
        source="environment.project_id", read_only=True, allow_null=True, default=None
    )
    client = serializers.IntegerField(
        source="environment.client_id", read_only=True, allow_null=True, default=None
    )
    text = serializers.SerializerMethodField()
    notes = serializers.SerializerMethodField()

    copies = serializers.SerializerMethodField()
    server_copy_removable = serializers.SerializerMethodField()

    @extend_schema_field(CopySerializer(many=True))
    def get_copies(self, obj: Backup) -> list[dict[str, Any]]:
        return list(CopySerializer(obj.copies.all(), many=True).data)

    def get_server_copy_removable(self, obj: Backup) -> bool:
        """Only when SHISO saw a copy that counts. SHISO removes nothing by this."""
        return any(copy.seen_at and copy.counts for copy in obj.copies.all())

    def get_text(self, obj: Backup) -> str:
        """What this backup is worth, or why there is none."""
        if obj.state == Backup.State.FAILED:
            return texts.ERRORS.get(obj.error, texts.ERRORS["unknown"])
        if obj.state == Backup.State.RUNNING:
            operation = obj.operation
            if operation and operation.state == Operation.State.NEEDS_ATTENTION:
                return texts.UNHEARD
            return texts.RUNNING if obj.started_at else texts.WAITING
        if obj.state == Backup.State.UNSURE:
            return texts.UNSURE
        if obj.state == Backup.State.EXPIRED:
            return texts.EXPIRED
        if obj.state == Backup.State.LOST:
            return texts.LOST
        return texts.COMPLETE if obj.complete else texts.NOT_COMPLETE

    @extend_schema_field(serializers.ListField(child=serializers.CharField()))
    def get_notes(self, obj: Backup) -> list[str]:
        if obj.complete is None:
            return []
        here = obj.state == Backup.State.CAPTURED
        return [
            *([texts.FILES] if obj.missing or obj.damaged else []),
            *([texts.LEFT_OUT] if obj.left_out else []),
            *([texts.ON_ITS_SERVER] if here else []),
            texts.NOT_CHECKED,
        ]

    def get_actions(self, obj: Backup) -> dict[str, dict[str, Any]]:
        return {}

    class Meta:
        model = Backup
        fields = [
            "id", "environment", "environment_name", "project", "project_name", "client",
            "client_name", "database_name", "odoo_version", "release", "type", "state",
            "state_label", "complete", "files", "bytes", "missing", "damaged", "left_out", "name",
            "manifest_sha256", "error", "text", "notes", "data_as_of", "received_at",
            "created_at", "started_at", "expires_at", "operation", "actions", "copies",
            "server_copy_removable",
        ]  # fmt: skip
        read_only_fields = fields


class BackupDetailSerializer(BackupSerializer):
    """With the command, which costs queries of its own."""

    command = serializers.SerializerMethodField()

    def get_text(self, obj: Backup) -> str:
        text = super().get_text(obj)
        if obj.error == "memory_limit" and (memory := services.memory_of(obj)):
            text = texts.MEMORY_LIMIT.format(memory)
        return f"{text} {texts.COMMAND_BELOW}" if self.get_command(obj) else text

    def get_command(self, obj: Backup) -> str:
        """What the server's administrator types to allow this backup; empty when that is not what
        is missing, and when the database or its service changed since."""
        if obj.error not in texts.NEEDS_COMMAND or not (obj.environment_id and obj.database_id):
            return ""
        return actions.command(obj.environment_id, obj.database_id)

    class Meta(BackupSerializer.Meta):
        fields = [*BackupSerializer.Meta.fields, "command"]
        read_only_fields = fields


def _prepare(rows: QuerySet[Backup], ctx: AuthorityContext, action: str | None) -> QuerySet[Backup]:
    return (
        rows.select_related("environment", "database__host", "operation")
        .prefetch_related("copies__destination", "copies__repository")
        .order_by("-created_at", "-id")
    )


BACKUP_API = ModelAPI(
    model="backup.Backup",
    prepare=_prepare,
    list_serializer=BackupSerializer,
    detail_serializer=BackupDetailSerializer,
    read_only=True,
    declared=False,  # no screen yet
    grouped=False,
    capability=VIEW_INVENTORY,
    filter_params={
        "environment": "environment_id",
        "project": "environment__project_id",
        "client": "environment__client_id",
    },
    filter_text={"state": "state", "type": "type", "operation": "operation_id"},
    ordering=("-created_at", "-id"),
    ordering_fields=("id", "state", "bytes", "created_at", "received_at"),
    search_fields=("environment_name", "project_name", "client_name", "database_name"),
)
BackupViewSet = model_viewset(BACKUP_API, standalone=True)
