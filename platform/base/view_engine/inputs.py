"""Public input descriptions derived only from the bound serializer fields."""

from typing import Any, cast

from django.core.exceptions import FieldDoesNotExist
from django.db import models
from rest_framework import serializers
from rest_framework.fields import empty


# No docstring: it would be the description of every row serializer in the OpenAPI file.
class WholeRow:
    # For the serializer of a list's row. The sent rows replace the stored ones, so a row is a
    # whole record also in a PATCH, where DRF would let its required cells be left out.
    def to_internal_value(self, data: Any) -> Any:
        row = cast("serializers.Serializer[Any]", self)
        if isinstance(data, dict):  # anything else is refused by the serializer itself
            missing = {
                str(field.field_name): [field.error_messages["required"]]
                for field in row._writable_fields
                if field.required and field.get_value(data) is empty
            }
            if missing:
                raise serializers.ValidationError(missing)
        return super().to_internal_value(data)  # type: ignore[misc]


def input_schema(
    field: serializers.Field[Any, Any, Any, Any], models: dict[str, Any] | None = None
) -> dict[str, Any]:
    data: dict[str, Any] = {"required": field.required, "type": "text"}
    if isinstance(field, serializers.ChoiceField):
        descriptions: dict[str, str] = getattr(field, "choice_descriptions", {})
        data.update(
            type="select",
            choices=[
                {
                    "value": key,
                    "label": str(label),
                    **({"description": d} if (d := descriptions.get(key)) else {}),
                }
                for key, label in field.choices.items()
            ],
        )
    elif isinstance(field, serializers.PrimaryKeyRelatedField):
        queryset = field.get_queryset()
        target = (models or {}).get(queryset.model._meta.label) if queryset is not None else None
        if target is None:
            raise ValueError(f"No declared list for reference input {field.field_name}.")
        data.update(type="reference", endpoint=target.endpoint)
    elif isinstance(field, serializers.ListSerializer) or (
        isinstance(field, serializers.ListField) and isinstance(field.child, serializers.Serializer)
    ):
        child = cast(serializers.Serializer[Any], field.child)
        data.update(
            type="lines",
            **({} if getattr(field, "reorderable", True) else {"reorderable": False}),
            columns=[
                {
                    "name": name,
                    "label": str(item.label or name.replace("_", " ").capitalize()),
                    "input": input_schema(item, models),
                    **({"weight": item.style["weight"]} if "weight" in item.style else {}),
                }
                for name, item in child.fields.items()
                if not item.read_only
            ],
        )
    elif field.style.get("input_type") == "password":
        data["type"] = "password"  # a write-only secret is typed masked
    elif isinstance(field, serializers.BooleanField):
        data["type"] = "checkbox"
    elif isinstance(field, (serializers.IntegerField, serializers.FloatField)):
        data["type"] = "number"
    elif isinstance(field, serializers.DateTimeField):
        data["type"] = "datetime"
    data.update(constraints(field))
    # a phone offers its email keys
    data.update({"inputmode": "email"} if isinstance(field, serializers.EmailField) else {})
    # the fields this one is judged with: a form that changes it sends them as it shows them
    pairs = getattr(getattr(field.parent, "Meta", None), "judged_with", {})
    if field.field_name in pairs:
        data["judged_with"] = list(pairs[field.field_name])
    return data


def constraints(field: serializers.Field[Any, Any, Any, Any]) -> dict[str, Any]:
    data: dict[str, Any] = {}
    if (default := model_default(field)) is not None:
        data["default"] = default
    for name in ("max_length", "min_length", "min_value", "max_value", "help_text"):
        value = getattr(field, name, None)
        if value is not None and value != "":
            data[name] = str(value) if name == "help_text" else value
    return data


def model_default(field: serializers.Field[Any, Any, Any, Any]) -> Any:
    """The model's own starting value of a plain column, as Odoo's `default_get`; the form starts
    a new record with it. Only a text, number or yes/no value is sent."""
    model = getattr(getattr(field.parent, "Meta", None), "model", None)
    try:
        column = model._meta.get_field(field.source) if model and field.source else None
    except FieldDoesNotExist:
        return None
    if not isinstance(column, models.Field) or not column.has_default():
        return None
    value = column.get_default()
    return value if isinstance(value, (bool, int, float, str)) and value != "" else None
