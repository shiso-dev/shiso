"""The shared actions wire shape; domain services own the checks."""

from functools import cached_property
from typing import Any

from django.db.models import Model
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from base.accounts.action_reasons import Missing, NotAllowed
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
                    "hidden": {"type": "boolean", "enum": [True]},
                    "quiet": {"type": "boolean", "enum": [True]},
                },
                "required": ["allowed", "reason"],
                "additionalProperties": False,
            },
        ]
    },
}


def actions(**reasons: str | None) -> dict[str, dict[str, Any]]:
    return {verb: _state(reason) for verb, reason in reasons.items()}


def _state(reason: str | None) -> dict[str, Any]:
    if reason is None:
        return {"allowed": True}
    hidden = {"hidden": True} if isinstance(reason, NotAllowed) else {}
    quiet = {"quiet": True} if isinstance(reason, Missing) else {}
    return {"allowed": False, "reason": reason, **hidden, **quiet}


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
        from base.inheritance import extension_actions

        data = super().to_representation(instance)
        if self.parent is None and "actions" in data:  # the record page, never a list row
            found = [
                (action, action.check(self.authority, instance))
                for action in extension_actions(instance._meta.label)
            ]
            data["actions"].update(
                actions(
                    **{
                        action.key: reason
                        for action, reason in found
                        if reason is None or action.shows_reason
                    }
                )
            )
        visible = self.visible_fields()
        return {key: value for key, value in data.items() if key in visible}
