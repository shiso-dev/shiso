"""The settings of one section, together: administrators read them and save them all at once."""

from collections.abc import Iterable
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
from base.configuration.api import value_input, words
from base.configuration.models import Setting, SettingValue
from base.configuration.record_settings import (
    INHERITED,
    Name,
    SettingFields,
    field_name,
    field_names,
)
from base.view_engine.model_api import reject_undeclared

VALUE = {"type": "string", "nullable": True}
FIELD = {
    "type": "object",
    "properties": {
        **{
            name: {"type": "string"}
            for name in (
                *("name", "label", "help", "default", "default_text"),
                *("warning", "warning_level", "other_warning"),
            )
        },
        "value_input": {"type": "object", "additionalProperties": True},
        **{name: {"type": "integer", "nullable": True} for name in ("minimum", "maximum")},
    },
    "required": [
        *("name", "label", "help", "value_input", "default", "default_text"),
        *("minimum", "maximum", "warning", "warning_level", "other_warning"),
    ],
}
FORM = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {"heading": {"type": "string"}, "fields": {"type": "array", "items": FIELD}},
        "required": ["heading", "fields"],
    },
}
SHOWN = {
    "type": "object",
    "properties": {
        "inherited_settings": INHERITED,
        "form": FORM,
        "different_for": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    **{
                        name: {"type": "string"}
                        for name in ("model", "level", "id", "name", "parent")
                    },
                    "settings": {"type": "array", "items": {"type": "string"}},
                    "values": {"type": "object", "additionalProperties": {"type": "string"}},
                },
                "required": ["model", "level", "id", "name", "settings", "values"],
            },
        },
    },
    "required": ["inherited_settings", "different_for", "form"],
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


def _parent(record: Any) -> list[tuple[str, str]]:
    """The key and the foreign key of the record directly above, where there is one."""
    return [("parent", up) for up in record.settings_parents[:1]]


def different_for(fields: dict[str, Name], settings: dict[str, Setting]) -> list[dict[str, Any]]:
    """Each record with a value of its own for one of `fields`, by name, for which, and that
    value as the screen says it."""
    models = {model._meta.label: model for model in configurable_models()}
    rows = SettingValue.objects.filter(setting__key__in={key for key, _ in fields.values()})
    own = {
        (key, kind, label, pk): raw
        for key, kind, label, pk, levels, raw in rows.values_list(
            "setting__key", "environment_type", "model", "record_id", "setting__levels", "value"
        )
        # else its module is not installed, or a release no longer declares the level
        if label in models and models[label].settings_level in levels
    }
    found: dict[tuple[str, str], dict[str, str]] = {}
    for name, (key, kind) in fields.items():
        for (*which, label, pk), raw in own.items():
            if which == [key, kind]:
                found.setdefault((label, pk), {})[name] = words(settings[key], raw)
    records = [
        (record, found[label, str(record.pk)])
        for label, model in models.items()
        for record in model._base_manager.prefetch_related(*model.settings_parents[:1]).filter(
            pk__in=[pk for own, pk in found if own == label]
        )
    ]
    return [
        {
            "model": record._meta.label_lower,
            "level": record.settings_level,
            "id": str(record.pk),
            "name": record.name,
            # two records under different ones are often called the same ("Production")
            **{level: getattr(record, up).name for level, up in _parent(record)},
            "settings": list(values_of),
            "values": values_of,
        }
        for record, values_of in sorted(
            records, key=lambda r: (r[0].name.casefold(), r[0]._meta.label, r[0].pk)
        )
    ]


def described(setting: Setting, environment_type: str) -> dict[str, Any]:
    """What a field of a setting is drawn from, on its page and on a record. `warning` is for a
    typed value outside the range, so it is there also while the stored one is inside."""
    level = setting.range_level
    default = setting.start(environment_type)
    return {
        "name": field_name(setting.key, environment_type),
        "label": setting.label,
        "help": setting.help,
        "value_input": value_input(setting),
        "default": default,
        "default_text": words(setting, default),
        "minimum": setting.minimum,
        "maximum": setting.maximum,
        "warning": setting.warning_text if level else "",
        "warning_level": level,
    }


def shown_field(setting: Setting, environment_type: str) -> dict[str, Any]:
    """`described`, and in `other_warning` all there is to say about the value for everybody."""
    outside = setting.range_text if setting.outside_range(setting.text(environment_type)) else ""
    said = " ".join(filter(None, [outside, services.other_warning(setting)]))
    return {**described(setting, environment_type), "other_warning": said}


def form_of(rows: Iterable[Setting], fields: dict[str, Name]) -> list[dict[str, Any]]:
    """The fields under their headings, both in the order of `rows`."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault(row.heading, []).extend(
            shown_field(row, kind) for key, kind in fields.values() if key == row.key
        )
    return [{"heading": heading, "fields": shown} for heading, shown in groups.items()]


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
        rows = list(Setting.objects.filter(key__in=keys).order_by("sequence", "key"))
        part.instance = {row.key: row for row in rows}
        return Response(
            {
                **part.data,
                "different_for": different_for(part.names, part.instance),
                "form": form_of(rows, part.names),
            }
        )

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
                    # a typed default is the default: no value of its own stays behind
                    chosen = None if raw == rows[key].start(kind) else raw or None
                    services.change(cast(User, request.user), rows[key], chosen, kind)
                except ValueError as exc:  # its limits changed since the check above
                    problems[name] = [f"The value {exc}."]
            if problems:
                raise serializers.ValidationError(problems)
        return self.shown(section)
