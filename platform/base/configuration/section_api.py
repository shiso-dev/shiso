"""The settings of one section, together: administrators read them and save them all at once."""

from functools import cached_property
from typing import Any, cast

from django.db import transaction
from django.http import Http404
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from base.accounts.models import User
from base.accounts.session_api import AdministratorOr404
from base.configurable import configurable_models
from base.configuration import services, values
from base.configuration.models import Setting, SettingValue
from base.configuration.record_settings import INHERITED, Name, SettingFields, field_names
from base.view_engine.model_api import reject_undeclared

VALUE = {"type": "string", "nullable": True}
SHOWN = {
    "type": "object",
    "properties": {
        "inherited_settings": INHERITED,
        "different_for": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    **{name: {"type": "string"} for name in ("model", "level", "id", "name")},
                    "settings": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["model", "level", "id", "name", "settings"],
            },
        },
    },
    "required": ["inherited_settings", "different_for"],
    "additionalProperties": VALUE,
}


class SectionSerializer(SettingFields):
    """`instance` is the settings of the section, by key."""

    @cached_property
    def names(self) -> dict[str, Name]:
        return field_names(lambda setting: setting.section == self.context["section"])

    def explained(self, instance: dict[str, Setting], name: Name) -> values.Explained:
        setting = instance[name.key]
        kind = name.environment_type
        return values.Explained(setting.chosen(kind), setting.unchosen(kind), None)


def different_for(fields: dict[str, Name]) -> list[dict[str, Any]]:
    """Each record with a value of its own for one of `fields`, by name, and for which."""
    models = {model._meta.label: model for model in configurable_models()}
    rows = SettingValue.objects.filter(setting__key__in={key for key, _ in fields.values()})
    own = {
        (key, kind, label, pk)
        for key, kind, label, pk, levels in rows.values_list(
            "setting__key", "environment_type", "model", "record_id", "setting__levels"
        )
        # else its module is not installed, or a release no longer declares the level
        if label in models and models[label].settings_level in levels
    }
    found: dict[tuple[str, str], list[str]] = {}
    for name, (key, kind) in fields.items():
        for *which, label, pk in own:
            if which == [key, kind]:
                found.setdefault((label, pk), []).append(name)
    records = [
        (record, found[label, str(record.pk)])
        for label, model in models.items()
        for record in model._base_manager.filter(pk__in=[pk for own, pk in found if own == label])
    ]
    return [
        {
            "model": record._meta.label_lower,
            "level": record.settings_level,
            "id": str(record.pk),
            "name": record.name,
            "settings": settings,
        }
        for record, settings in sorted(
            records, key=lambda r: (r[0].name.casefold(), r[0]._meta.label, r[0].pk)
        )
    ]


class SectionView(APIView):
    """A section nobody declares, and the settings without one (Configuration has those), are a
    404, as the whole address is for anybody but an administrator."""

    permission_classes = [AdministratorOr404]

    @staticmethod
    def part(section: str, **kwargs: Any) -> SectionSerializer:
        part = SectionSerializer(context={"section": section}, **kwargs)
        if not part.names:
            raise Http404
        return part

    def shown(self, section: str) -> Response:
        part = self.part(section)
        keys = {key for key, _ in part.names.values()}
        part.instance = {row.key: row for row in Setting.objects.filter(key__in=keys)}
        return Response({**part.data, "different_for": different_for(part.names)})

    @extend_schema(responses={200: SHOWN})
    def get(self, request: Request, section: str) -> Response:
        """The value chosen for everybody, or null, with the default that counts then."""
        return self.shown(section)

    @extend_schema(
        request={"application/json": {"type": "object", "additionalProperties": VALUE}},
        responses={200: SHOWN},
    )
    def patch(self, request: Request, section: str) -> Response:
        """All or nothing: each impossible value is named, and then none is stored."""
        part = self.part(section, data=request.data, partial=True)
        reject_undeclared(part, request.data)
        part.is_valid(raise_exception=True)
        sent = {part.names[name]: (name, raw) for name, raw in part.validated_data.items()}
        problems: dict[str, list[str]] = {}
        with transaction.atomic():
            # In one order for everybody, so that two who save at the same moment only wait.
            locked = Setting.objects.select_for_update(no_key=True).order_by("key")
            rows = {row.key: row for row in locked.filter(key__in={key for key, _ in sent})}
            for (key, kind), (name, raw) in sorted(sent.items()):
                try:
                    services.change(
                        cast(User, request.user), rows[key], raw or None, kind, deliberate=True
                    )
                except ValueError as exc:  # its limits changed since the check above
                    problems[name] = [f"The value {exc}."]
            if problems:
                raise serializers.ValidationError(problems)
        return self.shown(section)
