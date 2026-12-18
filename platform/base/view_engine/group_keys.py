"""Readable group keys and the only supported calendar periods."""

from typing import Any

from rest_framework.exceptions import ValidationError

PERIODS = ("day", "week", "month", "year")


def group_keys(groups: list[dict[str, Any]]) -> set[str]:
    return {
        key
        for group in groups
        for key in [group["key"], *[f"{group['key']}:{p}" for p in group.get("periods", [])]]
    }


def resolve_group(groups: list[dict[str, Any]], value: str) -> tuple[str, str]:
    if value not in group_keys(groups):
        raise ValidationError({"group_by": "Contains an unsupported field or period."})
    key, _, period = value.partition(":")
    group = next(group for group in groups if group["key"] == key)
    return key, period or ("month" if group.get("periods") else "")
