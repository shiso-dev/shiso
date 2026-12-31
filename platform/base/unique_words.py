"""A broken unique rule in plain words, at the field the person can change: one place for the
serializers of the engine and for what the database reports. The words are the model's: a
constraint's `violation_error_message`, a field's `error_messages["unique"]`, or else the sentence
made from the model's names."""

from collections.abc import Iterable
from typing import Any, cast

import psycopg
from django.apps import apps
from django.db import IntegrityError, connection, models
from rest_framework import serializers
from rest_framework.validators import UniqueTogetherValidator, UniqueValidator


def article(label: str) -> str:
    return "an" if label.lower().startswith(tuple("aeio")) else "a"


def unique_sentence(field: Any) -> str:
    """What a taken value of this unique field says."""
    model, label = str(field.model._meta.verbose_name), str(field.verbose_name)
    words = field.error_messages["unique"]
    if words != models.Field.default_error_messages["unique"]:
        return str(words % {"model_name": model, "field_label": label})
    return f"{article(model).capitalize()} {model} with this {label} already exists."


def rule_sentence(model: type[models.Model], name: str) -> str:
    """The words of the model's constraint `name`."""
    return next(str(c.violation_error_message) for c in model._meta.constraints if c.name == name)


def _field_to_change(serializer: Any, names: Iterable[str]) -> str | None:
    """The one field among `names` that the person types in; None: it is about them all."""
    fields = serializer.fields
    own = [
        name
        for name in names
        if name in fields
        and not fields[name].read_only
        and not isinstance(fields[name], serializers.RelatedField)
    ]
    return own[0] if len(own) == 1 else None


class AtField:
    """DRF's validator of a rule over several fields, answering at one of them."""

    requires_context = True

    def __init__(self, rule: UniqueTogetherValidator, field: str) -> None:
        self.rule, self.field = rule, field

    def __call__(self, attrs: Any, serializer: Any) -> None:
        try:
            self.rule(attrs, serializer)
        except serializers.ValidationError as error:
            if isinstance(error.detail, dict):  # a missing field, already at its place
                raise
            raise serializers.ValidationError({self.field: error.detail}) from None


def word_unique_rules[S: serializers.BaseSerializer[Any]](serializer: S) -> S:
    made: Any = serializer
    model = getattr(getattr(made, "Meta", None), "model", None)
    if model is None:
        return serializer
    for field in made.fields.values():
        for validator in field.validators:
            if isinstance(validator, UniqueValidator):
                validator.message = unique_sentence(model._meta.get_field(field.source))
    made.validators = [_placed(made, validator) for validator in made.validators]
    return serializer


def _placed(serializer: Any, rule: Any) -> Any:
    if not isinstance(rule, UniqueTogetherValidator):
        return rule
    field = _field_to_change(serializer, (*rule.fields, *cast(Any, rule).condition_fields))
    return AtField(rule, field) if field else rule


def _broken(error: IntegrityError) -> tuple[type[models.Model], str] | None:
    """The model and the name of the unique rule that the database says was broken."""
    cause = error.__cause__
    if not isinstance(cause, psycopg.errors.UniqueViolation):
        return None
    table, name = cause.diag.table_name, cause.diag.constraint_name
    model = next((m for m in apps.get_models() if m._meta.db_table == table), None)
    return (model, name) if model and name else None


def _unique_field(model: type[models.Model], name: str) -> Any:
    """The unique field behind a name the database made itself."""
    with connection.cursor() as cursor:
        found: dict[str, Any] = connection.introspection.get_constraints(
            cursor, model._meta.db_table
        )
    columns = found.get(name, {}).get("columns")
    return next((f for f in model._meta.fields if f.unique and [f.column] == columns), None)


def taken_in_database(error: IntegrityError, view: Any) -> dict[str, list[str]] | None:
    """The same sentence when two people save at the same moment and only the database sees it.
    None: not a rule a person can break here, so it stays an error of the server."""
    if not (broken := _broken(error)):
        return None
    model, name = broken
    serializer: Any = view.get_serializer() if hasattr(view, "api") else None
    own = getattr(getattr(serializer, "Meta", None), "model", None) is model
    rule: Any = next((c for c in model._meta.constraints if c.name == name), None)
    if rule:
        if rule.violation_error_message == rule.default_violation_error_message:
            return None
        words = str(rule.violation_error_message)
        condition = rule.condition.referenced_base_fields if rule.condition else ()
        names: Iterable[str] = (*rule.fields, *sorted(condition))
    else:
        field = _unique_field(model, name) if own else None
        if field is None or field.name not in serializer.fields:
            return None
        words, names = unique_sentence(field), (field.name,)
    at = _field_to_change(serializer, names) if own else None
    return {at or "non_field_errors": [words]}
