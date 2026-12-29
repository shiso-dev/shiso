"""Bounded JSON syntax and Q translation; browser conditions also need typed validation."""

import re
from typing import Any

from django.db.models import Q

OPERATORS = frozenset({"=", "!=", ">", ">=", "<", "<=", "in", "not in", "ilike", "any", "not any"})
FIELD_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)*$")


def leaf(token: Any) -> Any:
    if not isinstance(token, list) or len(token) != 3:
        raise ValueError("Expected [field, operator, value].")
    name, operator, value = token
    if (name, operator, value) == (1, "=", 1):
        return ("all",)  # Odoo's "every row": a real condition, so it survives an OR
    if not isinstance(name, str) or not FIELD_NAME.fullmatch(name):
        raise ValueError("Invalid domain field.")
    if not isinstance(operator, str) or operator not in OPERATORS:
        raise ValueError("Unsupported domain operator.")
    if operator in ("any", "not any"):
        return ("leaf", name, operator, parse(value))
    check_value(operator, value)
    return ("leaf", name, operator, value)


def check_value(operator: str, value: Any) -> None:
    if operator in ("in", "not in"):
        if not isinstance(value, list) or any(isinstance(v, (dict, list)) for v in value):
            raise ValueError("Membership needs an array of scalar values.")
    elif isinstance(value, (list, dict)) or (operator == "ilike" and not isinstance(value, str)):
        raise ValueError("Invalid domain value.")
    if operator in (">", ">=", "<", "<=") and (value is None or isinstance(value, bool)):
        raise ValueError("Comparison needs a number or string.")


def parse(domain: Any) -> Any:
    if not isinstance(domain, list) or len(domain) > 100:
        raise ValueError("A domain must be an array of at most 100 tokens.")
    index = 0

    def term(depth: int = 0) -> Any:
        nonlocal index
        if index >= len(domain) or depth > 30:
            raise ValueError("Incomplete or excessively nested domain.")
        token = domain[index]
        index += 1
        if isinstance(token, str) and token in ("&", "|", "!"):
            left = term(depth + 1)
            return (token, left) if token == "!" else (token, left, term(depth + 1))
        return leaf(token)

    tree: Any = ("true",)
    while index < len(domain):
        child = term()
        tree = child if tree == ("true",) else ("&", tree, child)
    return tree


def leaves(domain: list[Any]) -> list[tuple[str, str, Any]]:
    def walk(tree: Any) -> list[tuple[str, str, Any]]:
        if tree[0] in ("true", "all"):
            return []
        if tree[0] == "leaf":
            return [(tree[1], tree[2], tree[3])]
        return [leaf for child in tree[1:] for leaf in walk(child)]

    return walk(parse(domain))


def equal(left: Any, right: Any) -> bool:
    # JSON booleans are not numbers, unlike Python's bool/int inheritance.
    return isinstance(left, bool) == isinstance(right, bool) and left == right


def evaluate(domain: list[Any], record: dict[str, Any]) -> bool:
    return bool(holds(parse(domain), record))


def holds(tree: Any, record: dict[str, Any]) -> bool:
    kind = tree[0]
    if kind in ("true", "all"):
        return True
    if kind == "&":
        return holds(tree[1], record) and holds(tree[2], record)
    if kind == "|":
        return holds(tree[1], record) or holds(tree[2], record)
    if kind == "!":
        return not holds(tree[1], record)
    _, name, operator, right = tree
    left: Any = record
    for part in name.split("."):
        left = left.get(part) if isinstance(left, dict) else None
    return leaf_holds(left, operator, right)


def leaf_holds(left: Any, operator: str, right: Any) -> bool:
    if operator in ("any", "not any"):
        rows = left if isinstance(left, list) else [] if left is None else [left]
        found = any(holds(right, row) for row in rows if isinstance(row, dict))
        return bool(found == (operator == "any"))
    if operator in ("=", "!="):
        return bool(equal(left, right) == (operator == "="))
    if operator in ("in", "not in"):
        return bool(any(equal(left, item) for item in right) == (operator == "in"))
    if operator == "ilike":
        return isinstance(left, str) and right.lower() in left.lower()
    return ordered(left, operator, right)


def ordered(left: Any, operator: str, right: Any) -> bool:
    if left is None or isinstance(left, (bool, dict, list)):
        return False
    if isinstance(left, str) != isinstance(right, str):
        return False
    return bool(
        {
            ">": lambda: left > right,
            ">=": lambda: left >= right,
            "<": lambda: left < right,
            "<=": lambda: left <= right,
        }[operator]()
    )


def related(model: Any, path: str) -> tuple[str, Any, bool]:
    """The model a dotted path ends in, with the lookup to its parents and whether the last step
    is a reverse relation (`relations_out`)."""
    *parents, last = path.split(".")
    for name in parents:
        model = model._meta.get_field(name).related_model
    field = model._meta.get_field(last)
    return "__".join(parents), field, not field.concrete


def any_q(model: Any, path: str, sub: Any) -> Q:
    """`path any [domain]`: some row at the end of the relation matches; the sub-domain is read
    against that model. Always a subquery, so no join repeats a row."""
    prefix, field, reverse = related(model, path)
    prefix = f"{prefix}__" if prefix else ""
    rows = field.related_model._default_manager.filter(build_q(sub, None, field.related_model))
    if reverse:
        if field.field.null:  # `not in` a list with an empty value is never true
            rows = rows.filter(**{f"{field.field.name}__isnull": False})
        return Q(**{f"{prefix}pk__in": rows.values(field.field.name)})
    return Q(**{f"{prefix}{field.name}__in": rows.values("pk")})


def to_q(domain: list[Any], fields: dict[str, Any] | None, model: Any = None) -> Q:
    """Translate presets or validated conditions using the explicit parameter-to-lookup map.
    Without a map (`fields` None) a dotted path is the lookup, for rules; `any` needs `model`."""
    return build_q(parse(domain), fields, model)


def build_q(tree: Any, fields: dict[str, Any] | None, model: Any) -> Q:
    def visit(tree: Any) -> Q:
        kind = tree[0]
        if kind == "true":
            return Q()
        if kind == "all":
            return Q(pk__isnull=False)
        if kind == "&":
            return visit(tree[1]) & visit(tree[2])
        if kind == "|":
            return visit(tree[1]) | visit(tree[2])
        if kind == "!":
            # ~Q() is still Q(); represent the empty-domain truth explicitly here.
            return Q(pk__in=[]) if tree[1] == ("true",) else ~visit(tree[1])
        return leaf_q(tree, fields, model)

    return visit(tree)


def leaf_q(tree: Any, fields: dict[str, Any] | None, model: Any) -> Q:
    _, name, operator, value = tree
    if fields is not None and name not in fields:
        raise ValueError(f"Filter field {name!r} is outside the list allowlist.")
    lookup_name = name.replace(".", "__") if fields is None else fields[name]
    if callable(lookup_name):  # a computed field's `search`: `!= False` is "has a value"
        if operator not in ("=", "!=") or value is not False:
            raise ValueError(f"{name!r} can only be compared with False.")
        holds_value: Q = lookup_name()
        return holds_value if operator == "!=" else ~holds_value
    if operator in ("any", "not any"):
        found = any_q(model, lookup_name.replace("__", "."), value)
        return found if operator == "any" else ~found
    lookup = {
        "=": "exact",
        "!=": "exact",
        ">": "gt",
        ">=": "gte",
        "<": "lt",
        "<=": "lte",
        "in": "in",
        "not in": "in",
        "ilike": "icontains",
    }[operator]
    query = Q(**{f"{lookup_name}__{lookup}": value})
    if operator in ("in", "not in") and None in value:
        query |= Q(**{f"{lookup_name}__isnull": True})
    return ~query if operator in ("!=", "not in") else query
