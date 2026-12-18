"""The shared actions wire shape; domain services own the checks."""

from functools import cached_property
from typing import Any

from django.db.models import Model
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from base.accounts.authority import AuthorityContext

ACTIONS_SCHEMA = {
    "type": "object",
    "additionalProperties": {
        "oneOf": [
            {
                "type": "object",
                "properties": {"allowed": {"type": "boolean", "enum": [True]}},
                "required": ["allowed"],
                "additionalProperties": False,
            },
            {
                "type": "object",
                "properties": {
                    "allowed": {"type": "boolean", "enum": [False]},
                    "reason": {"type": "string"},
                },
                "required": ["allowed", "reason"],
                "additionalProperties": False,
            },
        ]
    },
}


def actions(**reasons: str | None) -> dict[str, dict[str, Any]]:
    return {
        verb: {"allowed": True} if reason is None else {"allowed": False, "reason": reason}
        for verb, reason in reasons.items()
    }


@extend_schema_field(ACTIONS_SCHEMA)
class ActionsField(serializers.SerializerMethodField):
    pass


class ActionSerializer[M: Model](serializers.ModelSerializer[M]):
    actions = ActionsField()

    @cached_property
    def authority(self) -> AuthorityContext:
        from base.accounts.scoping import authority_of

        return authority_of(self.context["request"])

    def get_actions(self, obj: M) -> dict[str, dict[str, Any]]:
        return {}

    def visible_fields(self) -> set[str]:
        """Fields this person could ever receive; object checks may narrow them further."""
        from base.view_engine.access import who_passes

        fields = set(self.fields)
        model = getattr(getattr(self, "Meta", None), "model", None)
        ctx = self.authority
        for name, spec in getattr(model, "_computed", {}).items():
            if spec.groups and name in fields:
                permission, _, level = spec.groups.partition(":")
                if not who_passes(permission, level, ctx):
                    fields.discard(name)
        return fields

    def to_representation(self, instance: M) -> dict[str, Any]:
        data = super().to_representation(instance)
        visible = self.visible_fields()
        return {key: value for key, value in data.items() if key in visible}
