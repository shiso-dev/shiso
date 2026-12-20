"""The resource fields the server workspace and the resource page read (decisions 0110, 0116).

`members` is built from `visibility.derived_for`, so a scoped caller gets only the environments
they may see; names are looked up for those ids alone, in one query per page of rows.
"""

from typing import Any, cast

from django.db.models.manager import BaseManager
from django.utils import timezone
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from discovery import visibility, workspace
from discovery.models import Resource
from discovery.observation import freshness
from fleet.permission_keys import DISCOVER_HOSTS

NAMED_KINDS = (Resource.Kind.RUNTIME, Resource.Kind.POSTGRES_SERVER)
TARGET = {
    "type": "array",
    "nullable": True,
    "items": {
        "type": "object",
        "properties": {
            "type": {"type": "string"},
            "id": {"type": "integer"},
            "name": {"type": "string"},
            "project": {"type": "integer"},
        },
        "required": ["type", "id", "name", "project"],
    },
}


def _member_ids(ctx: Any, resource: Resource) -> list[int]:
    if resource.kind not in NAMED_KINDS:
        return []
    return [m["environment"] for m in visibility.derived_for(ctx, resource).get("members", [])]


def _seen_environment(ctx: Any, resource: Resource) -> int | None:
    pk = resource.environment_id
    return pk if pk is not None and (ctx.is_administrator or pk in ctx.environment_ids) else None


class ResourceListSerializer(serializers.ListSerializer[Any]):
    """Look the environment names of the whole page up at once."""

    def to_representation(self, data: Any) -> Any:
        rows = list(data.all() if isinstance(data, BaseManager) else data)
        ctx = self.context["ctx"]
        ids = {i for r in rows for i in _member_ids(ctx, r)}
        ids |= {i for r in rows if (i := _seen_environment(ctx, r)) is not None}
        cast(dict[str, Any], self.context)["environment_targets"] = workspace.environment_targets(
            ids
        )
        return super().to_representation(rows)


class ResourceWorkspaceFields(serializers.Serializer[Any]):
    kind_label = serializers.SerializerMethodField()
    state_label = serializers.CharField(source="get_state_display", read_only=True)
    workspace_group = serializers.SerializerMethodField()
    workspace_rank = serializers.SerializerMethodField()
    isolation_label = serializers.SerializerMethodField()
    members = serializers.SerializerMethodField()
    environment_link = serializers.SerializerMethodField()
    looks_like = serializers.SerializerMethodField()
    workspace_route = serializers.SerializerMethodField()

    def _targets(self, ids: list[int]) -> list[dict[str, Any]] | None:
        names = self.context.get("environment_targets")
        if names is None:  # a single record
            names = workspace.environment_targets(ids)
        found = [names[i] for i in ids if i in names]
        return found or None

    def get_kind_label(self, obj: Resource) -> str:
        return workspace.KIND_LABELS.get(obj.kind, obj.kind)

    def get_workspace_group(self, obj: Resource) -> str:
        return workspace.workspace_group(obj)

    def get_workspace_rank(self, obj: Resource) -> int:
        return workspace.workspace_rank(obj, freshness(obj, timezone.now()))

    def get_isolation_label(self, obj: Resource) -> str | None:
        return workspace.isolation_label(obj)

    @extend_schema_field(TARGET)
    def get_members(self, obj: Resource) -> list[dict[str, Any]] | None:
        return self._targets(_member_ids(self.context["ctx"], obj))

    def get_looks_like(self, obj: Resource) -> str:
        return workspace.looks_like(obj, visibility.derived_for(self.context["ctx"], obj))

    @extend_schema_field(serializers.CharField(allow_null=True))
    def get_workspace_route(self, obj: Resource) -> str | None:
        link = self.get_environment_link(obj)
        return workspace.resource_route(
            obj,
            servers=self.context["ctx"].holds(DISCOVER_HOSTS, "all"),
            project=link[0]["project"] if link else None,
        )

    @extend_schema_field(TARGET)
    def get_environment_link(self, obj: Resource) -> list[dict[str, Any]] | None:
        pk = _seen_environment(self.context["ctx"], obj)
        return self._targets([] if pk is None else [pk])
