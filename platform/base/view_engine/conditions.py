"""Typed browser conditions over a person's readable filter allowlist, never free ORM paths."""

import json
import uuid
from collections import Counter
from collections.abc import Callable, Collection, Mapping
from typing import Any

from django.core.exceptions import FieldDoesNotExist
from django.db import models
from django.utils.dateparse import parse_datetime
from django.utils.timezone import is_aware
from rest_framework.exceptions import ValidationError
from rest_framework.request import Request

from base.accounts.list_permissions import may_read
from base.view_engine.declarations import Field, ModelViews, walk
from base.view_engine.domains import leaves, parse, to_q
from base.view_engine.registry import declarations

EQUALITY = ("=", "!=", "in", "not in")
COMPARISONS = ("<", "<=", ">", ">=")
LABELS = {
    "name": "Name",
    "id": "Reference",
    "kind": "Type",
    "state": "Status",
    "action_type": "Operation type",
    "action_version": "Version",
    "created_at": "Requested",
    "updated_at": "Updated",
    "environment": "Environment",
    "project": "Project",
    "client": "Client",
    "host_name": "Server",
    "owner_name": "Owner",
    "event_label": "Kind",
    "project__name": "Project",
    "client__name": "Client",
}


def shown_as(lookup: str) -> str:
    """The serializer field that shows a search lookup: `client__name` is read as `client_name`."""
    return lookup.replace("__", "_")


def column_of(lookup: str, fields: Mapping[str, Any], visible: Collection[str]) -> str:
    """The visible column that shows a search lookup, "" for none: by its name, or by its
    `source` (`incident__subject` is read as `subject`)."""
    name = shown_as(lookup)
    if name in visible:
        return name
    source = lookup.replace("__", ".")
    return next((n for n in visible if n in fields and fields[n].source == source), "")


def query_field(model: Any, lookup: str, follow: bool = True) -> Any:
    field: Any = None
    for part in lookup.split("__"):
        try:
            field = model._meta.get_field(part)  # a plain column that ends in _id (target_id)
        except FieldDoesNotExist:
            field = model._meta.get_field(part.removesuffix("_id"))  # the `project_id` of a link
        if field.is_relation:
            model = field.related_model
    return field.target_field if follow and isinstance(field, models.ForeignKey) else field


def field_label(declaration: ModelViews, model: Any, key: str, lookup: str, shown: str) -> str:
    """What a filter's field is called: as its column does, else as the form does, else as its
    model does. A label with "_" is a raw name that nobody wrote for a person."""
    for label in (
        shown,
        *(
            str(node.label)
            for node in walk(declaration.form)
            if isinstance(node, Field) and node.field in (key, f"{key}_label")
        ),
    ):
        if label and "_" not in label:
            return label
    named = query_field(model, lookup.split("__")[0], follow=False)
    return str(named.verbose_name).removeprefix("is ").capitalize()


def filter_options(declaration: ModelViews, request: Request) -> list[dict[str, Any]]:
    serializer = declaration.list_serializer(context={"request": request})
    visible = serializer.visible_fields()
    view = declaration.view()
    options = []
    for key, lookup in {**view.filter_params, **getattr(view, "filter_text", {})}.items():
        if not (
            key in visible
            or lookup.removesuffix("_id") in visible
            or ("targets" in visible and key in {"environment", "project", "client"})
        ):
            continue
        column = next(
            (
                node
                for node in declaration.list.children
                if isinstance(node, Field)
                and (node.reference_id == key or node.field == key or node.ordering == key)
            ),
            None,
        )
        if column and column.reference_id and column.field not in visible:
            continue  # Names withheld by the name rule are not offered as reference values.
        target = next((item for item in declarations().values() if item.route == f"/{key}s"), None)
        if target and not may_read(request, target.view):
            continue
        try:
            field = query_field(serializer.Meta.model, lookup)
        except FieldDoesNotExist:
            continue  # an annotation: groupable and filterable by id, not a typed condition
        kind = (
            "integer"
            if isinstance(field, models.IntegerField)
            else "number"
            if isinstance(field, (models.FloatField, models.DecimalField))
            else "datetime"
            if isinstance(field, models.DateTimeField)
            else "uuid"
            if isinstance(field, models.UUIDField)
            else "string"
        )
        labels = next((group.labels for group in declaration.list.group_by if group.key == key), {})
        options.append(
            {
                "key": key,
                "label": LABELS.get(key)
                or field_label(
                    declaration,
                    serializer.Meta.model,
                    key,
                    lookup,
                    column.label if column else "",
                ),
                "type": kind,
                "operators": [
                    *EQUALITY,
                    *(COMPARISONS if kind in {"integer", "number", "datetime"} else ()),
                ],
                "nullable": bool(field.null),
                "max_length": field.max_length,
                "choices": [
                    {"value": value, "label": labels.get(str(value), str(label))}
                    for value, label in field.flatchoices
                ],
                "suggestions": [
                    {"value": value, "label": label} for value, label in labels.items()
                ],
                **({"endpoint": target.endpoint} if target else {}),
            }
        )
    return _told_apart(options, declaration)


def _told_apart(options: list[dict[str, Any]], declaration: ModelViews) -> list[dict[str, Any]]:
    """Two fields never share a word: one that does takes what Group by calls it, so that the
    operations' `status` and `state` are "Status" and "State"."""
    words = Counter(option["label"] for option in options)
    groups = {group.key: group.label for group in declaration.list.group_by}
    for option in options:
        if words[option["label"]] > 1:
            option["label"] = groups.get(option["key"], option["label"])
    return options


def _has_type(item: Any, kind: str) -> bool:
    if kind == "integer":
        return type(item) is int
    if kind == "number":
        return type(item) in {int, float}
    return isinstance(item, str)


def _kind_valid(item: Any, kind: str) -> bool:
    if kind == "datetime":
        instant = parse_datetime(item)
        return instant is not None and is_aware(instant) and "T" in item
    if kind == "uuid":
        uuid.UUID(item)
    return True


def _fits(item: Any, field: dict[str, Any]) -> bool:
    if item is None:
        return bool(field["nullable"])
    kind = field["type"]
    if not (_has_type(item, kind) and _kind_valid(item, kind)):
        return False
    if isinstance(item, str) and len(item) > (field["max_length"] or 200):
        return False
    return not field["choices"] or item in [choice["value"] for choice in field["choices"]]


def _check_leaf(name: str, operator: str, value: Any, allowed: dict[str, dict[str, Any]]) -> None:
    if name not in allowed:
        raise ValueError(f"Filter field {name!r} is unavailable with your access.")
    field = allowed[name]
    if operator not in field["operators"]:
        raise ValueError(f"Operator {operator!r} is not allowed for {field['label']}.")
    values = value if operator in {"in", "not in"} else [value]
    if len(values) > 100:
        raise ValueError("Choose at most 100 values per condition.")
    if not all(_fits(item, field) for item in values):
        raise ValueError(f"A value for {field['label']} must have type {field['type']}.")


def validate_conditions(domain: Any, options: list[dict[str, Any]]) -> list[Any]:
    try:
        parse(domain)
        allowed = {item["key"]: item for item in options}
        for name, operator, value in leaves(domain):
            _check_leaf(name, operator, value, allowed)
        if len(json.dumps(domain, allow_nan=False)) > 8_000:
            raise ValueError("The custom filter is too large. Use fewer conditions or values.")
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValidationError({"domain": str(exc)}) from None
    return list(domain)


def read_conditions(value: str, options: list[dict[str, Any]]) -> list[Any]:
    try:
        if len(value) > 8_000:
            raise ValueError("The custom filter is too large.")
        domain = json.loads(value)
    except (ValueError, TypeError, RecursionError):
        raise ValidationError({"domain": "Expected a bounded JSON condition array."}) from None
    return validate_conditions(domain, options)


def condition_query(
    domain: list[Any],
    queryset: Any,
    mapping: dict[str, str],
    records: Mapping[str, Callable[[int], models.Q]],
) -> models.Q:
    """Each multi-valued relation leaf has its own existential match, like equality filters. A name
    in `records` is matched as the address matches it."""

    def by_record(name: str, operator: str, value: Any) -> models.Q | None:
        values = value if operator in {"in", "not in"} else [value]
        if name not in records or operator not in EQUALITY or None in values:
            return None
        found = models.Q(pk__in=[])
        for item in values:
            found |= records[name](item)
        return ~found if operator in {"!=", "not in"} else found

    def visit(tree: Any) -> models.Q:
        if tree[0] == "true":
            return models.Q()
        if tree[0] == "leaf":
            if (found := by_record(tree[1], tree[2], tree[3])) is not None:
                return found
            leaf = to_q([[tree[1], tree[2], tree[3]]], mapping)
            if "__" in mapping[tree[1]]:
                return models.Q(pk__in=queryset.filter(leaf).order_by().values("pk"))
            return leaf
        if tree[0] == "!":
            return ~visit(tree[1])
        left, right = visit(tree[1]), visit(tree[2])
        return left & right if tree[0] == "&" else left | right

    return visit(parse(domain))


def trim_conditions(domain: list[Any], options: list[dict[str, Any]]) -> list[Any]:
    """Prune complete subtrees, retaining valid prefix syntax even through OR and NOT."""
    try:
        return validate_conditions(domain, options)
    except ValidationError:
        pass

    def prune(tree: Any) -> list[Any] | None:
        if tree[0] == "true":
            return []
        if tree[0] == "leaf":
            leaf = [[tree[1], tree[2], tree[3]]]
            try:
                return validate_conditions(leaf, options)
            except ValidationError:
                return None
        children = [child for item in tree[1:] if (child := prune(item)) is not None]
        if not children:
            return None
        if tree[0] == "!":
            return ["!", *children[0]]
        return [tree[0], *children[0], *children[1]] if len(children) == 2 else children[0]

    try:
        return prune(parse(domain)) or []
    except (ValueError, TypeError):
        return []
